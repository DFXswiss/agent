"""Vectors of an operation handed to a central executor (04-crypto.md sections 4.15f and 4.15g, ADR-538 section 4b),
discovered by the runner's generator `agent_runner.crypto.vectors` through `SECTIONS`.

`central-result.json` (section 4.15f): a boot key, the session runner's device key with a `boot_sig` and one over
another operation, a sealed result and its body, the executor's own copy and a re-delivered result (sealed anew to the
boot key of a restarted guest), a pre-check answer, a git metadata answer and a large one of two parts, an archive of
two parts with its key items, a large result of two parts, and the executor's key with a signed value of each kind
(`check`, `gitstate`, `result`, `key`) under `central-answer-sig` and a signed archive part under `archive-channel`.

`central-item.json` (section 4.15g): two executor keys, an item of each kind sealed to the first, a params item with
the envelope of a commit snapshot and a git metadata item with only the envelope of its large form (descriptor, kind
and key item inside the item), and the cases the first refuses. The header of a transfer never travels in clear: the
large git metadata answer of `central-result.json` names it inside its seal as well, and a descriptor that does not
belong to its key item is refused in both files.

Every input is fixed (`fixed(label)`: keys, HPKE ephemeral keys, data keys and nonces), so the bytes are reproducible.
The parts of the vectors hold a few bytes each; a real part holds up to 1 MiB (`handover.PART_BYTES`), which the format
allows but does not require. Every case of `refused` names an operation of `OPS`, its arguments and its error; the
generator runs each one and refuses to write a case whose error differs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.central import handover
from agent_runner.crypto import aead, hpke, keys
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vectors import Section, fixed, fixed_id

Json = dict[str, Any]

SESSION = fixed_id("handover/session")
OPERATION = fixed_id("handover/operation")
OTHER_OPERATION = fixed_id("handover/operation-2")
DEVICE = fixed_id("handover/device")
EXECUTOR = fixed_id("handover/executor")
EXECUTOR_2 = fixed_id("handover/executor-2")
SEQ, SEQ_2 = 7, 9
SHORT = hpke.ENC_BYTES + aead.TAG_BYTES - 1
"""One byte below the shortest HPKE seal (`hpke_short`)."""


def _identity(label: str) -> keys.Identity:
    return keys.Identity.from_raw(fixed(f"handover/{label}/kem"), fixed(f"handover/{label}/sig"))


def _x25519(label: str) -> Any:
    return keys.x25519_private(fixed(f"handover/{label}"))


def _public(label: str) -> bytes:
    return keys.x25519_public_raw(_x25519(label))


def _changed(raw: bytes, index: int) -> bytes:
    found = bytearray(raw)
    found[index] ^= 1
    return bytes(found)


def _private(identity: keys.Identity) -> Json:
    return {
        "kem_private": b64u_encode(keys.x25519_private_raw(identity.kem)),
        "sig_private": b64u_encode(keys.ed25519_seed(identity.sig)),
        **identity.public(),
    }


def _b(value: object) -> bytes:
    return b64u_decode(value)


OPS: dict[str, Callable[[Json], object]] = {
    "verify_boot": lambda a: handover.verify_boot(
        _b(a["device_sig"]),
        boot_key=a["boot_key"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        boot_sig=a["boot_sig"],
    ),
    "open_result": lambda a: handover.open_result(keys.x25519_private(_b(a["private"])), a["fields"], _b(a["sealed"])),
    "open_answer": lambda a: handover.open_answer(
        keys.x25519_private(_b(a["private"])), a["kind"], a["fields"], _b(a["sealed"])
    ),
    "open_key": lambda a: handover.open_key(
        keys.x25519_private(_b(a["private"])), a["header"], a["recipient"], _b(a["sealed"])
    ),
    "open_parts": lambda a: handover.open_parts(_b(a["key"]), a["header"], [_b(part) for part in a["parts"]]),
    "verify_answer": lambda a: handover.verify_answer(
        _b(a["executor_sig"]),
        executor=a["executor"],
        kind=a["kind"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        sealed=_b(a["sealed"]),
        sig=a["sig"],
    ),
    "verify_part": lambda a: handover.verify_part(
        _b(a["executor_sig"]),
        executor=a["executor"],
        kind=a["kind"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        index=a["index"],
        part=_b(a["part"]),
        sig=a["sig"],
    ),
    "open_described_key": lambda a: handover.open_described_key(
        keys.x25519_private(_b(a["private"])),
        a["descriptor"],
        _b(a["sealed"]),
        direction=a["direction"],
        kind=a["kind"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        recipient=a["recipient"],
    ),
    "open_envelope": lambda a: handover.open_envelope(
        keys.x25519_private(_b(a["private"])),
        a["envelope"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        executor=a["executor"],
    ),
    "open_item": lambda a: handover.open_item(
        keys.x25519_private(_b(a["private"])),
        a["item"],
        operation_id=a["operation_id"],
        session_id=a["session_id"],
        executor=a["executor"],
        seq=a["seq"],
    ),
}


def run_op(op: str, args: Json) -> object:
    """Run one operation of `OPS` (the generator and the tests replay the refused cases with it)."""
    return OPS[op](args)


def refused(case: str, op: str, args: Json, error: str) -> Json:
    """A refused case; the generator checks that `op(args)` fails with exactly `error`."""
    try:
        run_op(op, args)
    except (CryptoError, handover.ItemRefused) as failure:
        if failure.code == error:
            return {"case": case, "op": op, "args": args, "error": error}
        raise RuntimeError(f"vector {case}: {failure.code} instead of {error}") from None
    raise RuntimeError(f"vector {case}: no error instead of {error}")


def _transfer(
    *,
    kind: str,
    direction: str,
    plaintext: bytes,
    label: str,
    recipients: list[tuple[str, bytes]],
) -> Json:
    """A transfer of two parts: its header, data key, key items (one per `(recipient, public key)`) and parts."""
    pieces = handover.split(plaintext, -(-len(plaintext) // 2))
    header = handover.transfer_header(
        direction=direction,
        kind=kind,
        operation_id=OPERATION,
        session_id=SESSION,
        size=len(plaintext),
        parts=len(pieces),
        sha256=handover.digest(plaintext),
    )
    key = fixed(f"handover/{label}/data-key")
    nonces = [fixed(f"handover/{label}/nonce-{index}", 12) for index in range(len(pieces))]
    items = [
        {
            "recipient": recipient,
            "sealed": b64u_encode(
                handover.seal_key(public, header, recipient, key, ephemeral=_x25519(f"{label}/eph-{recipient}"))
            ),
        }
        for recipient, public in recipients
    ]
    parts = handover.seal_parts(key, header, pieces, nonces=nonces)
    return {
        "plaintext": b64u_encode(plaintext),
        "header": header,
        "key": b64u_encode(key),
        "key_items": items,
        "parts": [b64u_encode(part) for part in parts],
    }


def _descriptor(header: Json) -> Json:
    return {name: header[name] for name in ("bytes", "parts", "sha256")}


def build_result() -> Json:
    """The section `central-result` (module docstring)."""
    device, executor = _identity("device"), _identity("executor")
    boot_public, boot_2_public = _public("boot"), _public("boot-2")
    boot_key, boot_key_2 = b64u_encode(boot_public), b64u_encode(boot_2_public)
    boot_sig = handover.sign_boot(device.sig, boot_key=boot_key, operation_id=OPERATION, session_id=SESSION)
    boot_sig_2 = handover.sign_boot(device.sig, boot_key=boot_key_2, operation_id=OPERATION, session_id=SESSION)
    boot_sig_other = handover.sign_boot(device.sig, boot_key=boot_key, operation_id=OTHER_OPERATION, session_id=SESSION)
    ids = {"executor": EXECUTOR, "operation_id": OPERATION, "session_id": SESSION}
    to_boot = handover.result_fields(**ids, recipient=handover.BOOT)
    own = handover.result_fields(**ids, recipient=EXECUTOR)
    op_type = "github.get_pull_request"
    result = {"number": 12, "state": "open", "title": "Grüsse aus Zürich"}
    sealed = handover.seal_result(boot_public, to_boot, op_type=op_type, result=result, ephemeral=_x25519("eph/result"))
    own_copy = handover.seal_result(
        executor.kem_public(), own, op_type=op_type, result=result, ephemeral=_x25519("eph/own")
    )
    redelivered = handover.seal_result(
        boot_2_public, to_boot, op_type=op_type, result=result, ephemeral=_x25519("eph/redelivered")
    )
    answer_ids = handover.answer_fields(**ids)
    check_body: Json = {
        "data": {"dedupe": {"repo": "example-org/example-repo", "tree_sha": "b" * 40}, "identity": "octo-cat"},
        "outcome": "passed",
    }
    check = handover.seal_answer(device.kem_public(), "check", answer_ids, check_body, ephemeral=_x25519("eph/check"))
    gitstate_body = {
        "base_sha": "a" * 40,
        "merge_prep": {"changed": ["README.md"], "markers": ["<<<<<<< pull request (feature/x)"]},
        "modes_kept": True,
        "workspace_digest": b64u_encode(fixed("handover/workspace-digest")),
    }
    gitstate = handover.seal_answer(
        device.kem_public(), "gitstate", answer_ids, gitstate_body, ephemeral=_x25519("eph/gitstate")
    )
    large_gitstate = _transfer(
        kind="gitstate",
        direction="down",
        plaintext=body_json(gitstate_body),
        label="large-gitstate",
        recipients=[(DEVICE, device.kem_public()), (EXECUTOR, executor.kem_public())],
    )
    # the descriptor travels inside the answer sealed to the runner's device key, the key item next to it
    large_gitstate_body: Json = {"large": _descriptor(large_gitstate["header"])}
    large_gitstate["body"] = large_gitstate_body
    large_gitstate["sealed"] = b64u_encode(
        handover.seal_answer(
            device.kem_public(), "gitstate", answer_ids, large_gitstate_body, ephemeral=_x25519("eph/large-gitstate")
        )
    )
    archive = _transfer(
        kind="checkout",
        direction="down",
        plaintext="the bytes of a tar of a checkout - Grüsse".encode(),
        label="archive",
        recipients=[(handover.BOOT, boot_public), (EXECUTOR, executor.kem_public())],
    )
    archive_descriptor = {name: archive["header"][name] for name in ("bytes", "parts", "sha256")}
    archive_result = {"archive": archive_descriptor, "repo": "example-org/example-repo"}
    archive_sealed = handover.seal_result(
        boot_public, to_boot, op_type="github.checkout", result=archive_result, ephemeral=_x25519("eph/archive")
    )
    whole = body_json({"result": {"body": "a long answer " * 8}, "type": "web.request"})
    large = _transfer(
        kind="result",
        direction="down",
        plaintext=whole,
        label="large-result",
        recipients=[(handover.BOOT, boot_public), (EXECUTOR, executor.kem_public())],
    )
    large_descriptor = {"large": {name: large["header"][name] for name in ("bytes", "parts", "sha256")}}
    large_sealed = handover.seal_result(
        boot_public, to_boot, op_type="web.request", result=large_descriptor, ephemeral=_x25519("eph/large")
    )
    archive_key = _b(archive["key_items"][0]["sealed"])
    signed_values = {"check": check, "gitstate": gitstate, "result": sealed, "key": archive_key}
    signatures = {
        kind: handover.sign_answer(executor.sig, kind=kind, sealed=value, **ids)
        for kind, value in signed_values.items()
    }
    part = _b(archive["parts"][0])
    part_sig = handover.sign_part(executor.sig, kind="checkout", index=0, part=part, **ids)
    executor_sig = executor.public()["sig"]
    boot_private = b64u_encode(fixed("handover/boot"))
    parts = archive["parts"]
    return {
        "description": (
            "04-crypto.md section 4.15f: an operation result sealed to the boot key, the answers to the session's "
            "runner, the executor's signatures and the chunked form (parts of a few bytes here, up to 1 MiB in use)"
        ),
        "ids": {**ids, "device_id": DEVICE, "other_operation_id": OTHER_OPERATION},
        "boot": {"private": boot_private, "public": boot_key},
        "boot_2": {"private": b64u_encode(fixed("handover/boot-2")), "public": boot_key_2},
        "device": _private(device),
        "executor": _private(executor),
        "boot_sig": boot_sig,
        "boot_sig_2": boot_sig_2,
        "result": {
            "type": op_type,
            "result": result,
            "fields": to_boot,
            "sealed": b64u_encode(sealed),
            "own_fields": own,
            "own_copy": b64u_encode(own_copy),
            "redelivered": b64u_encode(redelivered),
        },
        "check": {"fields": answer_ids, "body": check_body, "sealed": b64u_encode(check)},
        "gitstate": {"fields": answer_ids, "body": gitstate_body, "sealed": b64u_encode(gitstate)},
        "large_gitstate": large_gitstate,
        "archive": {**archive, "result": archive_result, "sealed": b64u_encode(archive_sealed)},
        "large_result": {**large, "result": large_descriptor, "sealed": b64u_encode(large_sealed)},
        "signatures": {
            kind: {"sealed": b64u_encode(signed_values[kind]), "sig": sig} for kind, sig in signatures.items()
        },
        "part_signature": {"kind": "checkout", "index": 0, "part": parts[0], "sig": part_sig},
        "refused": [
            refused(
                "boot_sig_of_another_operation",
                "verify_boot",
                {
                    "device_sig": device.public()["sig"],
                    "boot_key": boot_key,
                    "operation_id": OPERATION,
                    "session_id": SESSION,
                    "boot_sig": boot_sig_other,
                },
                "signature_invalid",
            ),
            refused(
                "result_under_another_operation",
                "open_result",
                {
                    "private": boot_private,
                    "fields": handover.result_fields(
                        executor=EXECUTOR, operation_id=OTHER_OPERATION, session_id=SESSION, recipient=handover.BOOT
                    ),
                    "sealed": b64u_encode(sealed),
                },
                "decrypt_failed",
            ),
            refused(
                "result_changed_byte",
                "open_result",
                {"private": boot_private, "fields": to_boot, "sealed": b64u_encode(_changed(sealed, 40))},
                "decrypt_failed",
            ),
            refused(
                "result_for_an_earlier_boot_key",
                "open_result",
                {"private": b64u_encode(fixed("handover/boot-2")), "fields": to_boot, "sealed": b64u_encode(sealed)},
                "decrypt_failed",
            ),
            refused(
                "result_short",
                "open_result",
                {"private": boot_private, "fields": to_boot, "sealed": b64u_encode(sealed[:SHORT])},
                "hpke_short",
            ),
            refused(
                "check_changed_byte",
                "open_answer",
                {
                    "private": _private(device)["kem_private"],
                    "kind": "check",
                    "fields": answer_ids,
                    "sealed": b64u_encode(_changed(check, 40)),
                },
                "decrypt_failed",
            ),
            refused(
                "key_item_for_another_recipient",
                "open_key",
                {
                    "private": _private(executor)["kem_private"],
                    "header": archive["header"],
                    "recipient": EXECUTOR,
                    "sealed": archive["key_items"][0]["sealed"],
                },
                "decrypt_failed",
            ),
            refused(
                "descriptor_does_not_match_key_item",
                "open_described_key",
                {
                    "private": _private(device)["kem_private"],
                    "descriptor": _descriptor(archive["header"]),
                    "sealed": large_gitstate["key_items"][0]["sealed"],
                    "direction": "down",
                    "kind": "gitstate",
                    "operation_id": OPERATION,
                    "session_id": SESSION,
                    "recipient": DEVICE,
                },
                "decrypt_failed",
            ),
            refused(
                "part_missing",
                "open_parts",
                {"key": archive["key"], "header": archive["header"], "parts": parts[:1]},
                "header_invalid",
            ),
            refused(
                "parts_reordered",
                "open_parts",
                {"key": archive["key"], "header": archive["header"], "parts": parts[::-1]},
                "decrypt_failed",
            ),
            refused(
                "part_changed_byte",
                "open_parts",
                {
                    "key": archive["key"],
                    "header": archive["header"],
                    "parts": [b64u_encode(_changed(part, 20)), parts[1]],
                },
                "decrypt_failed",
            ),
            *(
                refused(
                    f"{kind}_changed_byte_under_its_signature",
                    "verify_answer",
                    {
                        "executor_sig": executor_sig,
                        **ids,
                        "kind": kind,
                        "sealed": b64u_encode(_changed(signed_values[kind], 40)),
                        "sig": signatures[kind],
                    },
                    "signature_invalid",
                )
                for kind in ("check", "gitstate", "result", "key")
            ),
            refused(
                "part_changed_byte_under_its_signature",
                "verify_part",
                {
                    "executor_sig": executor_sig,
                    **ids,
                    "kind": "checkout",
                    "index": 0,
                    "part": b64u_encode(_changed(part, 20)),
                    "sig": part_sig,
                },
                "signature_invalid",
            ),
        ],
    }


def build_item() -> Json:
    """The section `central-item` (module docstring)."""
    first, second = _identity("executor"), _identity("executor-2")
    params_fields = handover.item_fields(kind="params", operation_id=OPERATION, session_id=SESSION)
    gitstate_fields = handover.item_fields(kind="gitstate", operation_id=OPERATION, session_id=SESSION)
    params_body = {"params": {"body": '{"name":"Zürich"}', "method": "POST", "url": "https://api.example.com/v1/items"}}
    gitstate_body = {
        "base_sha": "a" * 40,
        "merge_prep": None,
        "modes_kept": True,
        "workspace_digest": b64u_encode(fixed("handover/workspace-digest")),
    }

    def seal(label: str, item_fields: Json, body: Json, executor: str = EXECUTOR, seq: int = SEQ) -> Json:
        return handover.seal_item(
            first.kem_public(),
            item_fields,
            body,
            executor=executor,
            seq=seq,
            key=fixed(f"handover/item/{label}/key"),
            nonce=fixed(f"handover/item/{label}/nonce", 12),
            ephemeral=_x25519(f"item/{label}/eph"),
        )

    params = seal("params", params_fields, params_body)
    gitstate = seal("gitstate", gitstate_fields, gitstate_body)
    # upward transfers: the descriptor with its kind and the key item travel inside the item (`transfer`)
    snapshot = _transfer(
        kind="commit_snapshot",
        direction="up",
        plaintext="the bytes of the tar of one commit snapshot - Grüsse".encode(),
        label="snapshot",
        recipients=[(EXECUTOR, first.kem_public())],
    )
    large_gitstate = _transfer(
        kind="gitstate",
        direction="up",
        plaintext=body_json(gitstate_body),
        label="large-gitstate-item",
        recipients=[(EXECUTOR, first.kem_public())],
    )
    snapshot_envelope = handover.envelope(snapshot["header"], _b(snapshot["key_items"][0]["sealed"]))
    large_envelope = handover.envelope(large_gitstate["header"], _b(large_gitstate["key_items"][0]["sealed"]))
    snapshot_body = {**params_body, "transfer": snapshot_envelope}
    large_body = {"transfer": large_envelope}
    with_snapshot = seal("with-snapshot", params_fields, snapshot_body)
    large_item = seal("large-gitstate", gitstate_fields, large_body)
    mismatch = {**snapshot_envelope, "sha256": large_envelope["sha256"]}
    other = seal(
        "other",
        handover.item_fields(kind="params", operation_id=OTHER_OPERATION, session_id=SESSION),
        params_body,
    )
    under_second = seal("second", params_fields, params_body, executor=EXECUTOR_2)
    under_second["keys"] = [{**under_second["keys"][0], "device": EXECUTOR}]
    for_second = seal("for-second", params_fields, params_body, executor=EXECUTOR_2, seq=SEQ_2)
    entry = params["keys"][0]
    changed_content = {**params, "content": b64u_encode(_changed(_b(params["content"]), 20))}
    changed_key = {**params, "keys": [{**entry, "sealed": b64u_encode(_changed(_b(entry["sealed"]), 40))}]}
    opener = {"private": _private(first)["kem_private"], "operation_id": OPERATION, "session_id": SESSION}
    named = {"executor": EXECUTOR, "seq": SEQ}
    return {
        "description": (
            "04-crypto.md section 4.15g: items the guest (params) and the session's runner (gitstate) seal to the "
            "central executor the hub named for an operation"
        ),
        "ids": {"operation_id": OPERATION, "session_id": SESSION, "other_operation_id": OTHER_OPERATION},
        "executors": [
            {"device": EXECUTOR, "seq": SEQ, **_private(first)},
            {"device": EXECUTOR_2, "seq": SEQ_2, **_private(second)},
        ],
        "items": {
            "params": {"kind": "params", "body": params_body, "item": params},
            "gitstate": {"kind": "gitstate", "body": gitstate_body, "item": gitstate},
            "params_with_snapshot": {"kind": "params", "body": snapshot_body, "item": with_snapshot},
            "large_gitstate": {"kind": "gitstate", "body": large_body, "item": large_item},
        },
        "transfers": {"params_with_snapshot": snapshot, "large_gitstate": large_gitstate},
        "refused": [
            refused(
                "envelope_descriptor_does_not_match_key_item",
                "open_envelope",
                {
                    "private": _private(first)["kem_private"],
                    "envelope": mismatch,
                    "operation_id": OPERATION,
                    "session_id": SESSION,
                    "executor": EXECUTOR,
                },
                "decrypt_failed",
            ),
            refused("item_of_another_operation", "open_item", {**opener, **named, "item": other}, "params_invalid"),
            refused(
                "item_for_another_executor",
                "open_item",
                {**opener, **named, "item": for_second},
                "params_invalid",
            ),
            refused(
                "key_entry_under_the_second_executors_info",
                "open_item",
                {**opener, **named, "item": under_second},
                "decrypt_failed",
            ),
            refused(
                "content_changed_byte", "open_item", {**opener, **named, "item": changed_content}, "decrypt_failed"
            ),
            refused("key_changed_byte", "open_item", {**opener, **named, "item": changed_key}, "decrypt_failed"),
        ],
    }


SECTIONS = (Section("central-result", build_result), Section("central-item", build_item))
