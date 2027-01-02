"""Copied from src/agent_hub/deploy/approval.py.

What a reader of a deploy target's mailbox checks before a person signs (ADR-849 sections 3.4 and 7), pure functions.

The approval page and `agent-platform deploy pending` / `deploy sign` read the same entries with the target's reader
key and decide the same way; this module is the one rule set (the agent tool runs its copy in
`agent_runner.crypto.deploy`, ADR-027 section 2):

- `read` opens every entry of the target (a page item of `GET /v1/deploy-targets/{id}/entries`) and applies the
  "Checks of a reader after opening" of section 3.4. A proposal counts only when the device's signature over its text
  verifies with the target's device key in `dfx-deploy-proposal`, the text passes the gate's parser
  (`agent_hub.deploy.gate`), `meta.request` is its SHA-256, `meta.not_after` its `not-after`, and its repository,
  environment, branch and target are the target's. A signature counts only when `meta.request` names such a proposal,
  its namespace is `dfx-deploy-prd`, `meta.fingerprint` is the key's and it verifies over the proposal's text (an
  Ed25519 key or an approval passkey, `verify_approval`). The signature of an agent's own key counts only for an agent
  with full access that the reader's own verified log proves as active and unrevoked (`Agents`, `agent_unproven`
  otherwise; ADR-5312 section 9): the hub hands out no entry of a revoked agent, and the reader still decides by its
  own log. A status counts only with the device's signature in
  `dfx-deploy-status` and a text that names the target. Every other entry is a `Refusal` with its reason, never a
  refusal of the mailbox.
- `state_of` is the state of one request as section 7 shows it: the distinct fingerprints of the signatures that
  verify over its text ("signatures on the platform", a key counts once, T7), the newest status, and why it may not be
  signed any more: `request_expired`, `request_superseded` (a newer proposal the reader accepted), `request_deployed`
  (the signed text of a status names it; `meta.deployed` of its header is informational) or `request_invalid` (the
  gate's time rules).
- `open_requests` are the requests of a target that may still be signed; `check_signable` adds that the key has not
  signed this request yet (`key_signed`).

Every refusal is `Refused` with one of `CODES` and, where the gate gave one, its message as `detail`.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.deploy import gate, mailbox
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.errors import CryptoError

RP_ID = "agent.dfx.swiss"
ORIGIN = "https://" + RP_ID
"""The origin an approval passkey's signature must carry (the gate's `WEBAUTHN_ORIGIN`, T2)."""
REQUIRED = 2
"""Valid signatures by distinct keys the gate needs (T7)."""
STATUS_LINE = "dfx-deploy-status-v1"
CODES = frozenset(
    {
        "request_unknown",
        "entry_invalid",
        "proposal_signature_invalid",
        "request_invalid",
        "target_mismatch",
        "proposal_unknown",
        "namespace_invalid",
        "fingerprint_mismatch",
        "key_type_unsupported",
        "signature_invalid",
        "agent_unproven",
        "log_unavailable",
        "status_invalid",
        "request_expired",
        "request_superseded",
        "request_deployed",
        "key_signed",
    }
)


Agents = Callable[[bytes], bool | None]
"""What the reader's own verified membership log says of an Ed25519 key (ADR-5312 section 9, ADR-4880 section 7): None
when it is the key of no agent, True for the own key of an active agent with full access that no log of its person
revokes, False for the key of any other agent. The reader builds it from the log it verified itself, never from an
answer of the hub. A reader that could not read a log it needs for the answer - the hub did not answer, or a log did not
verify - says so: it raises `Refused("log_unavailable")`. The signature is not counted then either, but the reason
names the missing log, never the agent: what could not be read proves nothing against anybody."""


class Refused(Exception):
    """A refusal of an entry or of a request with its code (`CODES`) and the gate's message where there is one."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in CODES:
            raise ValueError(code)
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Target:
    """What a reader knows of a target: its ID, the device's Ed25519 key, the reader key and its sealed fields."""

    id: str
    device_sig_raw: bytes
    reader: X25519PrivateKey
    repository: str
    environment: str
    branch: str
    target: str
    release: bool = False


@dataclass(frozen=True)
class Proposal:
    seq: int
    request: gate.Request


@dataclass(frozen=True)
class Signature:
    seq: int
    request_id: str
    fingerprint: str
    armored: str


@dataclass(frozen=True)
class Status:
    seq: int
    text: str
    deployed: str
    """`meta.deployed` (informational)."""
    request: str
    """The `request` line of the signed status text (`none` or a request ID)."""


@dataclass(frozen=True)
class Refusal:
    seq: int
    kind: str
    request_id: str
    code: str
    detail: str = ""


@dataclass(frozen=True)
class Mailbox:
    proposals: tuple[Proposal, ...]
    signatures: tuple[Signature, ...]
    statuses: tuple[Status, ...]
    refused: tuple[Refusal, ...]


@dataclass(frozen=True)
class RequestState:
    proposal: Proposal
    fingerprints: tuple[str, ...]
    """Distinct fingerprints of the signatures that verify over the text, in the order they arrived."""
    status: Status | None
    """The newest status the reader accepted."""
    refusal: str | None
    detail: str = ""

    @property
    def request(self) -> gate.Request:
        return self.proposal.request


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def verify_approval(armored: str, text: str, agents: Agents | None = None) -> str:
    """Verify an approval signature over `text` in `dfx-deploy-prd`: an Ed25519 key, or an approval passkey whose
    signature carries user verification and the origin `ORIGIN` (T2). Returns the key's fingerprint. With `agents` an
    Ed25519 key that is the own key of an agent counts only for an agent the reader's verified log proves
    (`agent_unproven` otherwise, `log_unavailable` when the reader could not read a log it needs)."""
    try:
        blob = sshsig.blob_of_armored(armored)
        parsed = sshsig.parse(blob)
    except CryptoError:
        raise Refused("entry_invalid") from None
    if parsed.namespace != sshsig.NS_PRD:
        raise Refused("namespace_invalid")
    key = parsed.public_key
    message = text.encode("ascii")
    try:
        if key.startswith(_string(sshsig.ED25519)):
            raw = key[-32:]
            if sshsig.ed25519_key_blob(raw) != key:
                raise Refused("entry_invalid")
            sshsig.verify_ed25519(blob, message, raw, sshsig.NS_PRD)
            if agents is not None and agents(raw) is False:
                raise Refused("agent_unproven")
        elif key.startswith(_string(sshsig.SK_ECDSA)):
            point, application = sshsig.parse_sk_key_blob(key)
            sshsig.verify_webauthn(blob, message, point=point, application=application, origin=ORIGIN)
        else:
            raise Refused("key_type_unsupported")
    except CryptoError:
        raise Refused("signature_invalid") from None
    return sshsig.fingerprint(key)


def _proposal(target: Target, header: Mapping[str, Any], body: Mapping[str, Any]) -> gate.Request:
    try:
        text = mailbox.verify_device_body(dict(header), dict(body), target.device_sig_raw)
    except CryptoError:
        raise Refused("proposal_signature_invalid") from None
    try:
        request = gate.parse_any(text, release=target.release)
    except gate.Rejected as error:
        raise Refused("request_invalid", str(error)) from None
    meta = header["meta"]
    if meta["request"] != request.request_id or meta["not_after"] != gate.format_second(request.not_after):
        raise Refused("entry_invalid")
    found = (request.repository, request.environment, request.branch, request.target)
    if found != (target.repository, target.environment, target.branch, target.target):
        raise Refused("target_mismatch")
    return request


def _status(target: Target, seq: int, header: Mapping[str, Any], body: Mapping[str, Any]) -> Status:
    try:
        text = mailbox.verify_device_body(dict(header), dict(body), target.device_sig_raw)
    except CryptoError:
        raise Refused("status_invalid") from None
    lines = text[:-1].split("\n")
    if len(lines) < 5 or lines[0] != STATUS_LINE or lines[1] != "target " + target.target:
        raise Refused("status_invalid")
    request = lines[4][len("request ") :] if lines[4].startswith("request ") else ""
    return Status(seq, text, str(header["meta"]["deployed"]), request)


def _opened(item: object, target: Target) -> tuple[int, dict[str, Any], dict[str, Any]]:
    if not isinstance(item, dict) or not isinstance(item.get("seq"), int) or isinstance(item.get("seq"), bool):
        raise Refused("entry_invalid")
    try:
        header, body = mailbox.open_entry(item.get("entry"), "reader", target.reader)
    except CryptoError:
        raise Refused("entry_invalid") from None
    if header["target"] != target.id:
        raise Refused("entry_invalid")
    return int(item["seq"]), header, body


def read(items: Sequence[object], target: Target, agents: Agents | None = None) -> Mailbox:
    """Open and check every entry (module docstring); entries are taken in the order of their `seq`. `agents`: what the
    reader's verified log says of the key of a signature (`Agents`)."""
    opened: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    refused: list[Refusal] = []
    for index, item in enumerate(items):
        try:
            opened.append(_opened(item, target))
        except Refused as error:
            seq = item.get("seq") if isinstance(item, dict) else None
            refused.append(Refusal(seq if isinstance(seq, int) else -index - 1, "", "", error.code))
    opened.sort(key=lambda found: found[0])
    proposals: dict[str, Proposal] = {}
    statuses: list[Status] = []
    for seq, header, body in opened:
        kind, meta = str(header["kind"]), header["meta"]
        try:
            if kind == "proposal":
                request = _proposal(target, header, body)
                # the newest entry of a text counts, so a text proposed again supersedes the ones between (section 3.7)
                proposals[request.request_id] = Proposal(seq, request)
            elif kind == "status":
                statuses.append(_status(target, seq, header, body))
        except Refused as error:
            refused.append(Refusal(seq, kind, str(meta.get("request", "")), error.code, error.detail))
    signatures: list[Signature] = []
    for seq, header, body in opened:
        if header["kind"] != "signature":
            continue
        meta = header["meta"]
        request_id = str(meta["request"])
        try:
            proposal = proposals.get(request_id)
            if proposal is None:
                raise Refused("proposal_unknown")
            fingerprint = verify_approval(str(body["sig"]), proposal.request.text, agents)
            if fingerprint != meta["fingerprint"]:
                raise Refused("fingerprint_mismatch")
            signatures.append(Signature(seq, request_id, fingerprint, str(body["sig"])))
        except Refused as error:
            refused.append(Refusal(seq, "signature", request_id, error.code, error.detail))
    ordered = sorted(proposals.values(), key=lambda found: found.seq)
    return Mailbox(tuple(ordered), tuple(signatures), tuple(statuses), tuple(sorted(refused, key=lambda r: r.seq)))


def state_of(box: Mailbox, request_id: str, now: datetime) -> RequestState:
    """The state of one request at `now` (naive UTC); `Refused` with the reason of its proposal entry when the reader
    did not accept it, `request_unknown` when there is none."""
    proposal = next((found for found in box.proposals if found.request.request_id == request_id), None)
    if proposal is None:
        refusal = next((r for r in box.refused if r.kind == "proposal" and r.request_id == request_id), None)
        if refusal is not None:
            raise Refused(refusal.code, refusal.detail)
        raise Refused("request_unknown")
    fingerprints: list[str] = []
    for signature in box.signatures:
        if signature.request_id == request_id and signature.fingerprint not in fingerprints:
            fingerprints.append(signature.fingerprint)
    status = box.statuses[-1] if box.statuses else None
    code, detail = _why_closed(box, proposal, now)
    return RequestState(proposal, tuple(fingerprints), status, code, detail)


def _why_closed(box: Mailbox, proposal: Proposal, now: datetime) -> tuple[str | None, str]:
    request = proposal.request
    # only the device-signed status line counts; `meta.deployed` of the header is informational (section 3.4)
    if any(status.request == request.request_id for status in box.statuses):
        return "request_deployed", ""
    if any(found.seq > proposal.seq for found in box.proposals):
        return "request_superseded", ""
    if now > request.not_after:
        return "request_expired", ""
    try:
        gate.check_time(request, now)
    except gate.Rejected as error:
        return "request_invalid", str(error)
    return None, ""


def open_requests(box: Mailbox, now: datetime) -> list[RequestState]:
    """The requests of the target that may still be signed (at most the newest accepted proposal)."""
    found = [state_of(box, proposal.request.request_id, now) for proposal in box.proposals]
    return [state for state in found if state.refusal is None]


def check_signable(state: RequestState, fingerprint: str) -> None:
    """`Refused` when the request may not be signed any more, or this key has signed it already."""
    if state.refusal is not None:
        raise Refused(state.refusal, state.detail)
    if fingerprint in state.fingerprints:
        raise Refused("key_signed")


def compare_url(request: gate.Request) -> str:
    """The GitHub compare of the request (section 7): `base...commit`, for a release `base...head`, or the commit
    itself without a base."""
    head = request.head if request.release else request.commit
    if request.base == "none":
        return f"https://github.com/{request.repository}/commit/{head}"
    return f"https://github.com/{request.repository}/compare/{request.base}...{head}"
