"""Vectors of the deploy mailbox (`contracts/vectors/deploy-mailbox.json`, ADR-849 section 3), discovered by the
generator of `agent_hub.crypto.vectors` through `SECTIONS`.

A deploy device's hub client, the hub, the web client and the agent tool reproduce the positive part byte for byte:
the device keys (Ed25519 seed and X25519 private key) and the target's reader key, the three signed texts of the device
(hub request, proposal, status) as `ssh-keygen -Y sign` writes them (Ed25519 is deterministic), the one-line header
form of the hub request signature, and one entry of each kind with its header, body JSON, HPKE `info`, ephemeral keys
and the intermediate values of every HPKE setup. Negative vectors name the operations of `OPS` and fail with exactly
their code. The approval signature inside the `signature` entry is an Ed25519 SSHSIG of a person's SSH key; the passkey
form follows with step 2 of ADR-849.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import datetime
from typing import Any

from agent_hub.crypto import hpke
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, body_json, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.keys import (
    ed25519_private,
    ed25519_public_raw,
    x25519_private,
    x25519_public_raw,
)
from agent_hub.crypto.vectors import Section, fixed, fixed_id
from agent_hub.deploy import mailbox, sshsig

Json = dict[str, Any]
TS = "2026-12-15T09:00:05.000Z"
NOW = datetime(2026, 12, 15, 9, 0, 10)
TARGET = fixed_id("deploy/target")
REQUEST_TEXT = (
    "dfx-deploy-approval-v1\n"
    "repository DFXswiss/backend\n"
    "environment prd\n"
    "branch main\n"
    "target dfxcoreprd/api/dfx-api\n"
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
    "target dfxcoreprd/api/dfx-api\n"
    "time 2026-12-15T09:02:00Z\n"
    "deployed fedcba9876543210fedcba9876543210fedcba98\n"
    "request none\n"
)


def _b(value: object) -> bytes:
    return b64u_decode(value)


def _now(args: Json) -> datetime | None:
    value = args.get("now")
    return None if value is None else datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


OPS: dict[str, Callable[[Json], object]] = {
    "deploy_check_entry": lambda a: mailbox.check_entry(a["entry"], kind=a["kind"], target=a["target"], now=_now(a)),
    "deploy_open_entry": lambda a: mailbox.open_entry(a["entry"], a["recipient"], x25519_private(_b(a["kem_sk"]))),
    "deploy_verify_device_body": lambda a: mailbox.verify_device_body(
        *mailbox.open_entry(a["entry"], "reader", x25519_private(_b(a["reader_kem_sk"]))), _b(a["device_sig_pk"])
    ),
    "deploy_verify_device_request": lambda a: mailbox.verify_device_request(
        method=a["method"],
        path=a["path"],
        target=a["target"],
        time=a["time"],
        nonce=a["nonce"],
        body=a["body"].encode("utf-8"),
        signature=a["signature"],
        device_sig_raw=_b(a["device_sig_pk"]),
    ),
}


def negative(name: str, op: str, args: Json, error: str) -> Json:
    """A negative vector; `op(args)` must fail with exactly `error`."""
    try:
        OPS[op](args)
    except CryptoError as refused:
        if refused.code == error:
            return {"name": name, "op": op, "args": args, "error": error}
        raise RuntimeError(f"vector {name}: {refused.code} instead of {error}") from None
    raise RuntimeError(f"vector {name}: no error instead of {error}")


def _keys() -> Json:
    device_sig = ed25519_private(fixed("deploy/device/sig"))
    device_kem = x25519_private(fixed("deploy/device/kem"))
    reader = x25519_private(fixed("deploy/reader/kem"))
    approver = ed25519_private(fixed("deploy/approver/sig"))
    other = x25519_private(fixed("deploy/other/kem"))
    return {
        "device_sig": device_sig,
        "device_kem": device_kem,
        "reader": reader,
        "approver": approver,
        "other": other,
    }


def _entry(kind: str, label: str, meta: Json, body: Json, recipients: dict[str, bytes]) -> Json:
    header = {
        "enc_alg": mailbox.ENC_ALG,
        "id": fixed_id(f"deploy/entry/{label}"),
        "kind": kind,
        "meta": meta,
        "target": TARGET,
        "ts": TS,
        "v": 1,
    }
    ephemerals = {name: x25519_private(fixed(f"deploy/eph/{label}/{name}")) for name in recipients}
    entry = mailbox.seal_entry(header, body, recipients, ephemerals)
    setups = {}
    for name in sorted(recipients):
        info = mailbox.box_info(name, header)
        values = hpke.setup_values(ephemerals[name], recipients[name], info)
        setups[name] = {
            "ephemeral_sk": b64u_encode(fixed(f"deploy/eph/{label}/{name}")),
            "info": b64u_encode(info),
            **{key: b64u_encode(value) for key, value in sorted(values.items())},
        }
    return {"body_json": body_json(body).decode("utf-8"), "entry": entry, "header_canonical": canonical(header).decode(
        "ascii"
    ), "boxes": setups}


def build_deploy_mailbox() -> Json:
    k = _keys()
    device_sig_pk = ed25519_public_raw(k["device_sig"])
    device_kem_pk = x25519_public_raw(k["device_kem"])
    reader_pk = x25519_public_raw(k["reader"])
    rid = mailbox.request_id(REQUEST_TEXT)

    proposal_sig = sshsig.sign_ed25519(k["device_sig"], REQUEST_TEXT.encode("ascii"), sshsig.NS_PROPOSAL)
    status_sig = sshsig.sign_ed25519(k["device_sig"], STATUS_TEXT.encode("ascii"), sshsig.NS_STATUS)
    approval_sig = sshsig.sign_ed25519(k["approver"], REQUEST_TEXT.encode("ascii"), sshsig.NS_PRD)
    approver_line = sshsig.ed25519_key_line(ed25519_public_raw(k["approver"]))

    proposal = _entry(
        "proposal",
        "proposal",
        {"not_after": "2026-12-16T09:00:00Z", "request": rid},
        {"sig": proposal_sig, "text": REQUEST_TEXT, "v": 1},
        {"reader": reader_pk},
    )
    signature = _entry(
        "signature",
        "signature",
        {"fingerprint": sshsig.key_fingerprint_of(approval_sig), "request": rid},
        {"sig": approval_sig, "v": 1},
        {"device": device_kem_pk, "reader": reader_pk},
    )
    status = _entry(
        "status",
        "status",
        {"deployed": ""},
        {"sig": status_sig, "text": STATUS_TEXT, "v": 1},
        {"reader": reader_pk},
    )

    path = f"/v1/deploy-targets/{TARGET}/entries?after=17&limit=20"
    get_text = mailbox.device_request_text("GET", path, TARGET, "2026-12-15T09:00:10Z", fixed("deploy/nonce/get", 16)
                                           .hex(), b"")
    get_sig = sshsig.sign_ed25519(k["device_sig"], get_text, sshsig.NS_HUB)
    post_body = canonical(proposal["entry"])
    post_path = f"/v1/deploy-targets/{TARGET}/proposals"
    post_nonce = fixed("deploy/nonce/post", 16).hex()
    post_text = mailbox.device_request_text("POST", post_path, TARGET, "2026-12-15T09:00:10Z", post_nonce, post_body)
    post_sig = sshsig.sign_ed25519(k["device_sig"], post_text, sshsig.NS_HUB)

    get_request = {
        "body": "",
        "method": "GET",
        "nonce": fixed("deploy/nonce/get", 16).hex(),
        "path": path,
        "signature": sshsig.header_value(get_sig),
        "signature_armored": get_sig,
        "target": TARGET,
        "text": get_text.decode("ascii"),
        "time": "2026-12-15T09:00:10Z",
    }
    post_request = {
        "body": post_body.decode("ascii"),
        "method": "POST",
        "nonce": post_nonce,
        "path": post_path,
        "signature": sshsig.header_value(post_sig),
        "signature_armored": post_sig,
        "target": TARGET,
        "text": post_text.decode("ascii"),
        "time": "2026-12-15T09:00:10Z",
    }
    keys = {
        "approver_key_line": approver_line,
        "approver_sig_sk": b64u_encode(fixed("deploy/approver/sig")),
        "device_kem_pk": b64u_encode(device_kem_pk),
        "device_kem_sk": b64u_encode(fixed("deploy/device/kem")),
        "device_key_line": sshsig.ed25519_key_line(device_sig_pk),
        "device_sig_fingerprint": sshsig.fingerprint(sshsig.ed25519_key_blob(device_sig_pk)),
        "device_sig_pk": b64u_encode(device_sig_pk),
        "device_sig_sk": b64u_encode(fixed("deploy/device/sig")),
        "device_kem_fingerprint": sshsig.raw_fingerprint(device_kem_pk),
        "reader_kem_fingerprint": sshsig.raw_fingerprint(reader_pk),
        "reader_kem_pk": b64u_encode(reader_pk),
        "reader_kem_sk": b64u_encode(fixed("deploy/reader/kem")),
    }

    def dev_req(name: str, request: Json, error: str, **changes: object) -> Json:
        args = {key: request[key] for key in ("method", "path", "target", "time", "nonce", "body", "signature")}
        args.update(changes)
        args.setdefault("device_sig_pk", keys["device_sig_pk"])
        return negative(name, "deploy_verify_device_request", args, error)

    other_device = ed25519_private(fixed("deploy/other/sig"))
    status_as_hub = sshsig.sign_ed25519(k["device_sig"], get_text, sshsig.NS_STATUS)
    invalid: list[Json] = [
        dev_req("request_other_path", get_request, "signature_invalid", path=path.replace("after=17", "after=0")),
        dev_req("request_other_time", get_request, "signature_invalid", time="2026-12-15T09:00:11Z"),
        dev_req("request_other_body", post_request, "signature_invalid", body=post_request["body"] + " "),
        dev_req("request_other_method", post_request, "signature_invalid", method="PUT"),
        dev_req(
            "request_other_device_key",
            get_request,
            "signature_invalid",
            device_sig_pk=b64u_encode(ed25519_public_raw(other_device)),
        ),
        dev_req(
            "request_signed_in_status_namespace",
            get_request,
            "signature_invalid",
            signature=sshsig.header_value(status_as_hub),
        ),
        dev_req("request_signature_armored", get_request, "header_invalid", signature=get_sig),
        dev_req("request_nonce_upper_case", get_request, "header_invalid", nonce=get_request["nonce"].upper()),
        dev_req("request_time_with_millis", get_request, "header_invalid", time="2026-12-15T09:00:10.000Z"),
        dev_req("request_lower_case_method", get_request, "header_invalid", method="get"),
    ]

    def entry_check(name: str, entry: Json, kind: str, error: str, now: str | None = None) -> Json:
        args: Json = {"entry": entry, "kind": kind, "target": TARGET}
        if now is not None:
            args["now"] = now
        return negative(name, "deploy_check_entry", args, error)

    def changed(entry: Json, path: tuple[str, ...], value: object) -> Json:
        out = copy.deepcopy(entry)
        node = out
        for key in path[:-1]:
            node = node[key]
        if value is _DROP:
            del node[path[-1]]
        else:
            node[path[-1]] = value
        return out

    p = proposal["entry"]
    s = signature["entry"]
    invalid += [
        entry_check("entry_of_another_kind", p, "status", "header_invalid"),
        entry_check("entry_of_another_target", changed(p, ("header", "target"), fixed_id("deploy/other")),
                    "proposal", "header_invalid"),
        entry_check("proposal_with_device_box", changed(p, ("boxes", "device"), p["boxes"]["reader"]),
                    "proposal", "header_invalid"),
        entry_check("signature_without_device_box", changed(s, ("boxes", "device"), _DROP), "signature",
                    "header_invalid"),
        entry_check("meta_with_extra_key", changed(p, ("header", "meta", "commit"), "0" * 40), "proposal",
                    "header_invalid"),
        entry_check("request_id_upper_case", changed(p, ("header", "meta", "request"), rid.upper()), "proposal",
                    "header_invalid"),
        entry_check("fingerprint_malformed", changed(s, ("header", "meta", "fingerprint"), "SHA256:x"),
                    "signature", "header_invalid"),
        entry_check("box_too_short", changed(p, ("boxes", "reader"), b64u_encode(bytes(47))), "proposal",
                    "header_invalid"),
        entry_check("proposal_expired", p, "proposal", "header_invalid", now="2026-12-16T09:00:00Z"),
        entry_check("proposal_valid_too_long", p, "proposal", "header_invalid", now="2026-12-15T08:54:59Z"),
        entry_check("header_with_signature", changed(p, ("header", "sig"), "x"), "proposal", "header_invalid"),
        negative(
            "box_of_another_recipient_key",
            "deploy_open_entry",
            {"entry": p, "kem_sk": b64u_encode(fixed("deploy/other/kem")), "recipient": "reader"},
            "decrypt_failed",
        ),
        negative(
            "box_moved_to_another_header",
            "deploy_open_entry",
            {"entry": changed(p, ("header", "ts"), "2026-12-15T09:00:06.000Z"), "kem_sk": keys["reader_kem_sk"],
             "recipient": "reader"},
            "decrypt_failed",
        ),
        negative(
            "device_box_opened_as_reader",
            "deploy_open_entry",
            {"entry": changed(s, ("boxes", "reader"), s["boxes"]["device"]), "kem_sk": keys["reader_kem_sk"],
             "recipient": "reader"},
            "decrypt_failed",
        ),
        negative(
            "proposal_of_another_device",
            "deploy_verify_device_body",
            {"device_sig_pk": b64u_encode(ed25519_public_raw(other_device)), "entry": p,
             "reader_kem_sk": keys["reader_kem_sk"]},
            "signature_invalid",
        ),
        negative(
            "proposal_with_wrong_request_id",
            "deploy_verify_device_body",
            {"device_sig_pk": keys["device_sig_pk"], "entry": _wrong_request_entry(k, proposal_sig, reader_pk),
             "reader_kem_sk": keys["reader_kem_sk"]},
            "signature_invalid",
        ),
    ]

    return {
        "about": "Deploy mailbox of ADR-849 section 3: device keys, signed texts of the device, hub request "
        "authentication and one sealed entry of each kind (HPKE info binds recipient and header).",
        "approval_sig": approval_sig,
        "entries": {"proposal": proposal, "signature": signature, "status": status},
        "invalid": invalid,
        "keys": keys,
        "now": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "requests": {"get": get_request, "post": post_request},
        "request_id": rid,
        "request_text": REQUEST_TEXT,
        "signed": {"proposal": proposal_sig, "status": status_sig},
        "status_text": STATUS_TEXT,
        "target": TARGET,
    }


_DROP = object()


def _wrong_request_entry(k: Json, proposal_sig: str, reader_pk: bytes) -> Json:
    """A proposal whose `meta.request` names another text than the signed one in the body."""
    header = {
        "enc_alg": mailbox.ENC_ALG,
        "id": fixed_id("deploy/entry/wrong-request"),
        "kind": "proposal",
        "meta": {"not_after": "2026-12-16T09:00:00Z", "request": "0" * 64},
        "target": TARGET,
        "ts": TS,
        "v": 1,
    }
    eph = {"reader": x25519_private(fixed("deploy/eph/wrong-request/reader"))}
    return mailbox.seal_entry(header, {"sig": proposal_sig, "text": REQUEST_TEXT, "v": 1}, {"reader": reader_pk}, eph)


SECTIONS = [Section("deploy-mailbox", build_deploy_mailbox)]
