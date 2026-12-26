"""Copied from src/agent_hub/deploy/vectors.py.

Vector cases of the deploy mailbox (ADR-849 section 3).

`build_deploy_mailbox` builds, from fixed inputs only, what a deploy device's hub client, the hub, the web client and
the agent tool must reproduce byte for byte: the device keys (Ed25519 seed and X25519 private key) and the target's
reader key with their fingerprints, the three signed texts of the device (hub request, proposal, status) as
`ssh-keygen -Y sign` writes them (Ed25519 is deterministic), the one-line header form of the hub request signature, and
one entry of each kind with its header, body JSON, HPKE `info`, ephemeral keys and the intermediate values of every
HPKE setup. Negative cases name the operations of `OPS` and fail with exactly their code.

The tests build the cases at run time. The file `contracts/vectors/deploy-mailbox.json` is written from them: step 5 of
ADR-849 (the hub's device API) registered the section in `SECTIONS`, and the generator's currency test compares it.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.deploy import mailbox
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, canonical
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import ed25519_private, ed25519_public_raw, x25519_private, x25519_public_raw
from agent_runner.crypto.vectors import Section, fixed, fixed_id

Json = dict[str, Any]
TS = "2026-12-15T09:00:05.000Z"
SIGNED_AT = "2026-12-15T09:00:10Z"
TARGET = fixed_id("deploy/target")
REQUEST_TEXT = (
    "dfx-deploy-approval-v1\n"
    "repository example-org/service\n"
    "environment prd\n"
    "branch main\n"
    "target host-a/api/service\n"
    "commit 0123456789abcdef0123456789abcdef01234567\n"
    "base fedcba9876543210fedcba9876543210fedcba98\n"
    "rollback no\n"
    "artifact source\n"
    "issued 2026-12-15T09:00:00Z\n"
    "not-after 2026-12-16T09:00:00Z\n"
    "nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f\n"
)
STATUS_TEXT = (
    "dfx-deploy-status-v1\n"
    "target host-a/api/service\n"
    "time 2026-12-15T09:02:00Z\n"
    "deployed fedcba9876543210fedcba9876543210fedcba98\n"
    "request none\n"
)
_DROP = object()


def _b(value: object) -> bytes:
    return b64u_decode(value)


def _now(args: Json) -> datetime | None:
    value = args.get("now")
    return None if value is None else mailbox.parse_second_time(value)


def _check(a: Json) -> object:
    return mailbox.check_entry(a["entry"], kind=a["kind"], target=a["target"], now=_now(a))


def _open(a: Json) -> object:
    return mailbox.open_entry(a["entry"], a["recipient"], x25519_private(_b(a["kem_sk"])))


def _device_body(a: Json) -> object:
    header, body = mailbox.open_entry(a["entry"], "reader", x25519_private(_b(a["reader_kem_sk"])))
    return mailbox.verify_device_body(header, body, _b(a["device_sig_pk"]))


def _device_request(a: Json) -> None:
    mailbox.verify_device_request(
        method=a["method"],
        path=a["path"],
        target=a["target"],
        time=a["time"],
        nonce=a["nonce"],
        body=a["body"].encode("utf-8"),
        signature=a["signature"],
        device_sig_raw=_b(a["device_sig_pk"]),
    )


OPS: dict[str, Callable[[Json], object]] = {
    "deploy_check_entry": _check,
    "deploy_open_entry": _open,
    "deploy_verify_device_body": _device_body,
    "deploy_verify_device_request": _device_request,
}


def negative(name: str, op: str, args: Json, error: str) -> Json:
    """A negative case; `op(args)` must fail with exactly `error`."""
    try:
        OPS[op](args)
    except CryptoError as refused:
        if refused.code == error:
            return {"name": name, "op": op, "args": args, "error": error}
        raise RuntimeError(f"vector {name}: {refused.code} instead of {error}") from None
    raise RuntimeError(f"vector {name}: no error instead of {error}")


def _sig_key(label: str) -> Ed25519PrivateKey:
    return ed25519_private(fixed(f"deploy/{label}/sig"))


def _kem_key(label: str) -> X25519PrivateKey:
    return x25519_private(fixed(f"deploy/{label}/kem"))


def _header(kind: str, label: str, meta: Json) -> Json:
    return {
        "enc_alg": mailbox.ENC_ALG,
        "id": fixed_id(f"deploy/entry/{label}"),
        "kind": kind,
        "meta": meta,
        "target": TARGET,
        "ts": TS,
        "v": 1,
    }


def _entry(kind: str, meta: Json, body: Json, recipients: dict[str, bytes]) -> Json:
    """One sealed entry with the intermediate values of every box."""
    header = _header(kind, kind, meta)
    ephemerals = {name: x25519_private(fixed(f"deploy/eph/{kind}/{name}")) for name in recipients}
    entry = mailbox.seal_entry(header, body, recipients, ephemerals)
    setups: Json = {}
    for name in sorted(recipients):
        info = mailbox.box_info(name, header)
        values = hpke.setup_values(ephemerals[name], recipients[name], info)
        setup = {key: b64u_encode(value) for key, value in sorted(values.items())}
        setup["ephemeral_sk"] = b64u_encode(fixed(f"deploy/eph/{kind}/{name}"))
        setup["info"] = b64u_encode(info)
        setups[name] = setup
    return {
        "body_json": body_json(body).decode("utf-8"),
        "boxes": setups,
        "entry": entry,
        "header_canonical": canonical(header).decode("ascii"),
    }


def _keys() -> Json:
    device_sig_pk = ed25519_public_raw(_sig_key("device"))
    device_kem_pk = x25519_public_raw(_kem_key("device"))
    reader_pk = x25519_public_raw(_kem_key("reader"))
    return {
        "approver_key_line": sshsig.ed25519_key_line(ed25519_public_raw(_sig_key("approver"))),
        "device_kem_fingerprint": sshsig.raw_fingerprint(device_kem_pk),
        "device_kem_pk": b64u_encode(device_kem_pk),
        "device_kem_sk": b64u_encode(fixed("deploy/device/kem")),
        "device_key_line": sshsig.ed25519_key_line(device_sig_pk),
        "device_sig_fingerprint": sshsig.fingerprint(sshsig.ed25519_key_blob(device_sig_pk)),
        "device_sig_pk": b64u_encode(device_sig_pk),
        "device_sig_sk": b64u_encode(fixed("deploy/device/sig")),
        "reader_kem_fingerprint": sshsig.raw_fingerprint(reader_pk),
        "reader_kem_pk": b64u_encode(reader_pk),
        "reader_kem_sk": b64u_encode(fixed("deploy/reader/kem")),
    }


def _signed() -> Json:
    request = REQUEST_TEXT.encode("ascii")
    return {
        "approval": sshsig.sign_ed25519(_sig_key("approver"), request, sshsig.NS_PRD),
        "proposal": sshsig.sign_ed25519(_sig_key("device"), request, sshsig.NS_PROPOSAL),
        "status": sshsig.sign_ed25519(_sig_key("device"), STATUS_TEXT.encode("ascii"), sshsig.NS_STATUS),
    }


def _entries(keys: Json, signed: Json) -> Json:
    rid = mailbox.request_id(REQUEST_TEXT)
    reader = {"reader": _b(keys["reader_kem_pk"])}
    both = {"device": _b(keys["device_kem_pk"]), **reader}
    proposal_meta = {"not_after": "2026-12-16T09:00:00Z", "request": rid}
    proposal_body = {"sig": signed["proposal"], "text": REQUEST_TEXT, "v": 1}
    signature_meta = {"fingerprint": sshsig.key_fingerprint_of(signed["approval"]), "request": rid}
    status_body = {"sig": signed["status"], "text": STATUS_TEXT, "v": 1}
    return {
        "proposal": _entry("proposal", proposal_meta, proposal_body, reader),
        "signature": _entry("signature", signature_meta, {"sig": signed["approval"], "v": 1}, both),
        "status": _entry("status", {"deployed": ""}, status_body, reader),
    }


def _request(method: str, path: str, label: str, body: bytes) -> Json:
    """One device request to the hub, signed as `ssh-keygen -Y sign -n dfx-deploy-hub` signs it."""
    nonce = fixed(f"deploy/nonce/{label}", 16).hex()
    text = mailbox.device_request_text(method=method, path=path, target=TARGET, time=SIGNED_AT, nonce=nonce, body=body)
    armored = sshsig.sign_ed25519(_sig_key("device"), text, sshsig.NS_HUB)
    return {
        "body": body.decode("ascii"),
        "method": method,
        "nonce": nonce,
        "path": path,
        "signature": sshsig.header_value(armored),
        "signature_armored": armored,
        "target": TARGET,
        "text": text.decode("ascii"),
        "time": SIGNED_AT,
    }


def _requests(entries: Json) -> Json:
    get_path = f"/v1/deploy-targets/{TARGET}/entries?after=17&limit=20"
    post_path = f"/v1/deploy-targets/{TARGET}/proposals"
    post_body = canonical(entries["proposal"]["entry"])
    return {"get": _request("GET", get_path, "get", b""), "post": _request("POST", post_path, "post", post_body)}


def _changed(entry: Json, path: tuple[str, ...], value: object) -> Json:
    out = copy.deepcopy(entry)
    node = out
    for key in path[:-1]:
        node = node[key]
    if value is _DROP:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return out


def _request_negatives(keys: Json, requests: Json) -> list[Json]:
    def case(name: str, which: str, error: str, **changes: object) -> Json:
        request = requests[which]
        args = {key: request[key] for key in ("method", "path", "target", "time", "nonce", "body", "signature")}
        args["device_sig_pk"] = keys["device_sig_pk"]
        args.update(changes)
        return negative(name, "deploy_verify_device_request", args, error)

    get = requests["get"]
    other = b64u_encode(ed25519_public_raw(_sig_key("other")))
    status_sig = sshsig.sign_ed25519(_sig_key("device"), get["text"].encode("ascii"), sshsig.NS_STATUS)
    return [
        case("request_other_path", "get", "signature_invalid", path=get["path"].replace("after=17", "after=0")),
        case("request_other_time", "get", "signature_invalid", time="2026-12-15T09:00:11Z"),
        case("request_other_body", "post", "signature_invalid", body=requests["post"]["body"] + " "),
        case("request_other_method", "post", "signature_invalid", method="PUT"),
        case("request_other_device_key", "get", "signature_invalid", device_sig_pk=other),
        case("request_in_status_namespace", "get", "signature_invalid", signature=sshsig.header_value(status_sig)),
        case("request_signature_armored", "get", "header_invalid", signature=get["signature_armored"]),
        case("request_nonce_upper_case", "get", "header_invalid", nonce=get["nonce"].upper()),
        case("request_time_with_millis", "get", "header_invalid", time="2026-12-15T09:00:10.000Z"),
        case("request_lower_case_method", "get", "header_invalid", method="get"),
    ]


def _check_negatives(entries: Json) -> list[Json]:
    def case(name: str, entry: Json, kind: str, now: str | None = None, error: str = "header_invalid") -> Json:
        args: Json = {"entry": entry, "kind": kind, "target": TARGET}
        if now is not None:
            args["now"] = now
        return negative(name, "deploy_check_entry", args, error)

    p = entries["proposal"]["entry"]
    s = entries["signature"]["entry"]
    upper = p["header"]["meta"]["request"].upper()
    not_ascii = _changed(p, ("header", "meta", "not_after"), "2026-12-16T09:00:00Zä")
    return [
        case("entry_of_another_kind", p, "status"),
        case("entry_of_another_target", _changed(p, ("header", "target"), fixed_id("deploy/other")), "proposal"),
        case("proposal_with_device_box", _changed(p, ("boxes", "device"), p["boxes"]["reader"]), "proposal"),
        case("signature_without_device_box", _changed(s, ("boxes", "device"), _DROP), "signature"),
        case("meta_with_extra_key", _changed(p, ("header", "meta", "commit"), "0" * 40), "proposal"),
        case("request_id_upper_case", _changed(p, ("header", "meta", "request"), upper), "proposal"),
        case("fingerprint_malformed", _changed(s, ("header", "meta", "fingerprint"), "SHA256:x"), "signature"),
        case("box_too_short", _changed(p, ("boxes", "reader"), b64u_encode(bytes(47))), "proposal"),
        case("proposal_expired", p, "proposal", now="2026-12-16T09:00:00Z"),
        case("proposal_valid_too_long", p, "proposal", now="2026-12-15T08:54:59Z"),
        case("header_with_signature", _changed(p, ("header", "sig"), "x"), "proposal"),
        case("meta_not_ascii", not_ascii, "proposal", error="non_ascii"),
    ]


def _wrong_request_entry(keys: Json, signed: Json) -> Json:
    """A proposal whose `meta.request` names another text than the one signed in its body."""
    meta = {"not_after": "2026-12-16T09:00:00Z", "request": "0" * 64}
    header = _header("proposal", "wrong-request", meta)
    body = {"sig": signed["proposal"], "text": REQUEST_TEXT, "v": 1}
    ephemerals = {"reader": x25519_private(fixed("deploy/eph/wrong-request/reader"))}
    return mailbox.seal_entry(header, body, {"reader": _b(keys["reader_kem_pk"])}, ephemerals)


def _non_ascii_entry(keys: Json, signed: Json) -> Json:
    """A proposal whose text is not printable ASCII, sealed by hand (`seal_entry` refuses to seal it)."""
    text = REQUEST_TEXT.replace("example-org", "exämple-org")
    header = _header("proposal", "non-ascii", {"not_after": "2026-12-16T09:00:00Z", "request": "0" * 64})
    body = body_json({"sig": signed["proposal"], "text": text, "v": 1})
    ephemeral = x25519_private(fixed("deploy/eph/non-ascii/reader"))
    info = mailbox.box_info("reader", header)
    sealed = hpke.seal(_b(keys["reader_kem_pk"]), info, body, ephemeral)
    return {"boxes": {"reader": b64u_encode(sealed)}, "header": header}


def _open_negatives(keys: Json, signed: Json, entries: Json) -> list[Json]:
    p = entries["proposal"]["entry"]
    s = entries["signature"]["entry"]
    reader_sk = keys["reader_kem_sk"]
    moved = _changed(p, ("header", "ts"), "2026-12-15T09:00:06.000Z")
    swapped = _changed(s, ("boxes", "reader"), s["boxes"]["device"])
    other_kem = b64u_encode(fixed("deploy/other/kem"))
    other_sig = b64u_encode(ed25519_public_raw(_sig_key("other")))
    wrong = _wrong_request_entry(keys, signed)

    def opened(name: str, entry: Json, kem_sk: str, error: str = "decrypt_failed") -> Json:
        args: Json = {"entry": entry, "kem_sk": kem_sk, "recipient": "reader"}
        return negative(name, "deploy_open_entry", args, error)

    def device_body(name: str, entry: Json, device_sig_pk: str) -> Json:
        args: Json = {"device_sig_pk": device_sig_pk, "entry": entry, "reader_kem_sk": reader_sk}
        return negative(name, "deploy_verify_device_body", args, "signature_invalid")

    return [
        opened("box_of_another_key", p, other_kem),
        opened("box_moved_to_another_header", moved, reader_sk),
        opened("device_box_as_reader", swapped, reader_sk),
        opened("proposal_text_not_ascii", _non_ascii_entry(keys, signed), reader_sk, "header_invalid"),
        device_body("proposal_of_another_device", p, other_sig),
        device_body("proposal_with_wrong_request_id", wrong, keys["device_sig_pk"]),
    ]


def build_deploy_mailbox() -> Json:
    """Every positive and negative case of the deploy mailbox."""
    keys = _keys()
    signed = _signed()
    entries = _entries(keys, signed)
    requests = _requests(entries)
    invalid = _request_negatives(keys, requests) + _check_negatives(entries) + _open_negatives(keys, signed, entries)
    return {
        "about": "Deploy mailbox of ADR-849 section 3: device keys, signed texts of the device, hub request "
        "authentication and one sealed entry of each kind (HPKE info binds recipient and header).",
        "entries": entries,
        "invalid": invalid,
        "keys": keys,
        "request_id": mailbox.request_id(REQUEST_TEXT),
        "request_text": REQUEST_TEXT,
        "requests": requests,
        "signed": signed,
        "status_text": STATUS_TEXT,
        "target": TARGET,
    }


SECTIONS: list[Section] = [Section("deploy-mailbox", build_deploy_mailbox)]
"""Registered with step 5 of ADR-849 (the device API): the generator writes `contracts/vectors/deploy-mailbox.json`."""
