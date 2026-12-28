"""U-HUB-deploy (mailbox API): the sealed mailbox of a deploy target and its device API at the hub (ADR-849 sections
3.4 to 3.6, 03-api.md section 4.21).

The device proposes, writes its status and reads the entries with requests it signs in `dfx-deploy-hub` (no session of
the hub); a member who reads the workgroup stores a signature and reads the entries. Covered: the sequence numbers,
idempotent repeats and conflicts, the hub's checks of an entry, every refusal of the device authentication (missing
headers, forms, unknown and retired targets, clock skew, another target's key or path, another body, a replayed
nonce), foreign workgroups, the rate limits, the three audit items of ADR-849 section 8 with exactly their keys and
without any text, signature, label or repository, and the exact requests of the shared vectors
(`contracts/vectors/deploy-mailbox.json`), which are what the device's hub client sends.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.crypto.encoding import canonical
from agent_hub.crypto.keys import ed25519_private, x25519_private
from agent_hub.crypto.vectors import fixed
from agent_hub.deploy import entries, mailbox, vectors
from agent_hub.http import limits
from tests.platform.hub.deploy.support import BODY_LABEL, Bench, Device, second_time

CASES = vectors.build_deploy_mailbox()


def _error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def test_the_device_and_a_member_fill_and_read_the_mailbox(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created(scene.writer)
    proposal, text = bench.proposal(target, device)
    posted = bench.post_entry("proposal", device, target, proposal)
    assert (posted.status_code, posted.json()) == (201, {"seq": 1})
    # the same entry again: its seq, nothing stored twice
    again = bench.post_entry("proposal", device, target, proposal)
    assert (again.status_code, again.json()) == (200, {"seq": 1})
    signature = bench.signature(target, device, text)
    signed = scene.reader.browser.post(f"/v1/deploy-targets/{target}/signatures", json=signature)
    assert (signed.status_code, signed.json()) == (201, {"seq": 2})
    status = bench.post_entry("status", device, target, bench.status(target, device))
    assert (status.status_code, status.json()) == (201, {"seq": 3})

    page = bench.entries(device, target)
    assert page.status_code == 200, page.text
    body = page.json()
    assert [item["seq"] for item in body["entries"]] == [1, 2, 3]
    assert (body["more"], body["next"]) == (False, 3)
    assert body["entries"][0]["entry"] == proposal
    assert body["entries"][1]["entry"] == signature
    # the device opens the signature with its receive key, the reader every box
    header, opened = mailbox.open_entry(body["entries"][1]["entry"], "device", device.kem)
    assert header["kind"] == "signature"
    assert str(opened["sig"]).startswith("-----BEGIN SSH SIGNATURE-----")
    proposal_header, read = mailbox.open_entry(body["entries"][0]["entry"], "reader", device.reader)
    assert mailbox.verify_device_body(proposal_header, read, device.sig.public_key().public_bytes_raw()) == text
    # pages: after and limit, `more` and `next`
    first = bench.entries(device, target, after=0, limit=2).json()
    assert ([item["seq"] for item in first["entries"]], first["more"], first["next"]) == ([1, 2], True, 2)
    last = bench.entries(device, target, after=3, limit=2).json()
    assert (last["entries"], last["more"], last["next"]) == ([], False, 3)
    # a member reads the same page with a session
    member = scene.reader.browser.get(f"/v1/deploy-targets/{target}/entries", params={"after": "1"})
    assert [item["seq"] for item in member.json()["entries"]] == [2, 3]
    # newest first: `before` and limit, `next` the lowest seq returned
    path = f"/v1/deploy-targets/{target}/entries"
    newest = scene.reader.browser.get(path, params={"before": str(2**53 - 1), "limit": "2"}).json()
    assert ([item["seq"] for item in newest["entries"]], newest["more"], newest["next"]) == ([3, 2], True, 2)
    assert newest["entries"][1]["entry"] == signature
    oldest = scene.reader.browser.get(path, params={"before": "2", "limit": "2"}).json()
    assert ([item["seq"] for item in oldest["entries"]], oldest["more"], oldest["next"]) == ([1], False, 1)
    none = scene.reader.browser.get(path, params={"before": "1"}).json()
    assert (none["entries"], none["more"], none["next"]) == ([], False, 1)
    both = scene.reader.browser.get(path, params={"before": "3", "after": "1"})
    assert _error(both) == (400, "request_invalid")

    audit = [row[5] for row in bench.desk.audit("deploy.entry")]
    request = mailbox.request_id(text)
    assert audit == [
        {"target": target, "seq": 1, "kind": "proposal", "request": request, "by": "device"},
        {
            "target": target,
            "seq": 2,
            "kind": "signature",
            "request": request,
            "fingerprint": signature["header"]["meta"]["fingerprint"],
            "by": scene.reader.id,
        },
        {"target": target, "seq": 3, "kind": "status", "request": "", "by": "device"},
    ]
    assert text not in str(bench.rows("SELECT detail FROM hub.audit"))


def _armor_lines(armored: object) -> list[str]:
    """The base64 lines of an armored SSHSIG, without its two armor lines."""
    return [line for line in str(armored).split("\n") if line and not line.startswith("-----")]


AUDIT_KEYS = {
    "deploy.target": ({"target", "wg", "action", "by"}, set()),
    "deploy.entry": ({"target", "seq", "kind", "request", "by"}, {"fingerprint"}),
    "deploy.auth_refused": ({"target", "reason"}, set()),
}
"""The detail keys of the three audit items of ADR-849 section 8: required and optional."""


def test_the_audit_items_of_a_target_carry_no_text_signature_label_or_repository(bench: Bench) -> None:
    """ADR-849 section 8: `deploy.target`, `deploy.entry` and `deploy.auth_refused` over a target's whole life -
    created, its people changed, a proposal, a signature, a status, the reads, a refused device request, retired -
    carry exactly their keys, and no column of any audit row holds a request or status text, a signature, a label, a
    repository or a gate target."""
    scene = bench.desk.scene
    target, device = bench.created(scene.writer)
    path = f"/v1/deploy-targets/{target}/ask"
    asked = scene.admin.browser.put(path, json={"ask": [scene.writer.id], "expected_version": 1})
    assert asked.status_code == 200, asked.text
    proposal, text = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code == 201
    signature = bench.signature(target, device, text, Ed25519PrivateKey.generate())
    signed = scene.reader.browser.post(f"/v1/deploy-targets/{target}/signatures", json=signature)
    assert signed.status_code == 201, signed.text
    request = mailbox.request_id(text)
    status = bench.status(target, device, deployed=request)
    assert bench.post_entry("status", device, target, status).status_code == 201
    assert bench.entries(device, target).status_code == 200
    assert scene.reader.browser.get(f"/v1/deploy-targets/{target}/entries").status_code == 200
    refused = bench.device("GET", f"/v1/deploy-targets/{target}/entries", Device(), target)
    assert _error(refused) == (401, "signature_invalid")
    assert scene.writer.browser.post(f"/v1/deploy-targets/{target}/retire", json={}).status_code == 200

    details = {action: [row[5] for row in bench.desk.audit(action)] for action in AUDIT_KEYS}
    assert details["deploy.target"] == [
        {"target": target, "wg": bench.wg, "action": "created", "by": scene.writer.id},
        {"target": target, "wg": bench.wg, "action": "people_changed", "by": scene.admin.id},
        {"target": target, "wg": bench.wg, "action": "retired", "by": scene.writer.id},
    ]
    fingerprint = signature["header"]["meta"]["fingerprint"]
    assert details["deploy.entry"] == [
        {"target": target, "seq": 1, "kind": "proposal", "request": request, "by": "device"},
        {
            "target": target,
            "seq": 2,
            "kind": "signature",
            "request": request,
            "fingerprint": fingerprint,
            "by": scene.reader.id,
        },
        {"target": target, "seq": 3, "kind": "status", "request": request, "by": "device"},
    ]
    assert details["deploy.auth_refused"] == [{"target": target, "reason": "signature_invalid"}]
    for action, (required, optional) in AUDIT_KEYS.items():
        for detail in details[action]:
            assert required <= set(detail) <= required | optional, (action, detail)

    _, proposal_body = mailbox.open_entry(proposal, "reader", device.reader)
    _, signature_body = mailbox.open_entry(signature, "device", device.kem)
    _, status_body = mailbox.open_entry(status, "reader", device.reader)
    # the stored rows are searched as their repr, where a line break is `\n`: whole texts are no canaries, their
    # distinctive lines are
    canaries = [BODY_LABEL, "example-org/service", "host-a/api/service"]
    canaries += [line for line in text.splitlines() if line.split(" ")[0] in ("commit", "base", "nonce", "issued")]
    status_lines = str(status_body["text"]).splitlines()
    canaries += [line for line in status_lines if line.split(" ")[0] in ("dfx-deploy-status-v1", "time", "deployed")]
    assert len(canaries) == 3 + 4 + 3
    for body in (proposal_body, signature_body, status_body):
        canaries += _armor_lines(body["sig"])
    stored = str(bench.rows("SELECT * FROM hub.audit"))
    assert [canary for canary in canaries if canary in stored] == []


def test_an_entry_with_a_known_id_and_other_bytes_is_a_conflict(bench: Bench) -> None:
    target, device = bench.created()
    proposal, _ = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code == 201
    other, _ = bench.proposal(target, device)
    other["header"]["id"] = proposal["header"]["id"]
    resealed = json.loads(json.dumps(other))
    assert _error(bench.post_entry("proposal", device, target, resealed)) == (409, "event_conflict")


def test_the_hub_checks_every_entry(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    # a proposal valid for more than 24 hours and 5 minutes, and an expired one
    too_long, _ = bench.proposal(target, device, hours=24.2)
    assert _error(bench.post_entry("proposal", device, target, too_long, checked=False)) == (400, "header_invalid")
    expired, _ = bench.proposal(target, device, hours=-1)
    assert _error(bench.post_entry("proposal", device, target, expired, checked=False)) == (400, "header_invalid")
    # an entry of another kind or for another target
    status = bench.status(target, device)
    wrong = bench.post_entry("proposal", device, target, status, checked=False)
    assert _error(wrong) == (400, "header_invalid")
    other_target, other_device = bench.created()
    foreign, _ = bench.proposal(other_target, other_device)
    assert _error(bench.post_entry("proposal", device, target, foreign, checked=False)) == (400, "header_invalid")
    # a signature without the device's box
    _proposal, text = bench.proposal(target, device)
    signature = bench.signature(target, device, text)
    del signature["boxes"]["device"]
    stored = scene.reader.browser.post(
        f"/v1/deploy-targets/{target}/signatures", json=signature, extensions={"contract": False}
    )
    assert _error(stored) == (400, "header_invalid")
    # a string outside printable ASCII in the header
    bad, _ = bench.proposal(target, device)
    bad["header"]["meta"]["not_after"] = bad["header"]["meta"]["not_after"] + "ä"
    body = json.dumps(bad, ensure_ascii=False).encode("utf-8")
    refused = bench.device("POST", f"/v1/deploy-targets/{target}/proposals", device, target, body=body, checked=False)
    assert _error(refused) == (400, "non_ascii")
    # no JSON at all, and a body above 64 KiB
    junk = bench.device("POST", f"/v1/deploy-targets/{target}/proposals", device, target, body=b"{", checked=False)
    assert _error(junk) == (400, "header_invalid")
    large = bench.device(
        "POST", f"/v1/deploy-targets/{target}/proposals", device, target, body=b" " * 65537, checked=False
    )
    assert _error(large) == (413, "size_exceeded")
    assert bench.rows("SELECT count(*) FROM hub.deploy_entry") == [(0,)]


def test_every_refusal_of_the_device_authentication(bench: Bench) -> None:
    target, device = bench.created()
    path = f"/v1/deploy-targets/{target}/entries?after=0&limit=20"
    hub = bench.hub
    # without the headers, a member's route would need a session: the device's answer is signature_missing
    assert _error(hub.anon.get(path)) == (401, "signature_missing")
    for malformed in (
        {"X-Deploy-Nonce": "A" * 32},
        {"X-Deploy-Time": "2026-11-21T12:00:00.000Z"},
        {"X-Deploy-Signature": "-----BEGIN SSH SIGNATURE-----"},
    ):
        assert _error(bench.device("GET", path, device, target, headers=malformed)) == (400, "header_invalid")
    assert _error(bench.device("GET", path.replace(target, "not-a-target"), device, target)) == (400, "header_invalid")
    # an unknown target
    unknown = "0193d5c4-8f00-7000-8000-000000000999"
    assert _error(bench.device("GET", path.replace(target, unknown), device, unknown)) == (404, "not_found")
    # the clock: at most 300 seconds apart
    skewed = second_time(hub.clock() - timedelta(seconds=301))
    assert _error(bench.device("GET", path, device, target, time=skewed)) == (401, "time_skew")
    assert (
        bench.device("GET", path, device, target, time=second_time(hub.clock() + timedelta(seconds=299))).status_code
        == 200
    )
    # another key, another path, another target in the text, another body
    assert _error(bench.device("GET", path, device, target, key=Device().sig)) == (401, "signature_invalid")
    signed_other = path.replace("after=0", "after=1")
    assert _error(bench.device("GET", path, device, target, signed_path=signed_other)) == (401, "signature_invalid")
    other_target, _ = bench.created()
    assert _error(bench.device("GET", path, device, target, signed_target=other_target)) == (401, "signature_invalid")
    proposal, _ = bench.proposal(target, device)
    body = canonical(proposal)
    tampered = bench.device(
        "POST", f"/v1/deploy-targets/{target}/proposals", device, target, body=body + b" ", signed_body=body
    )
    assert _error(tampered) == (401, "signature_invalid")
    # a replayed nonce
    nonce = "0123456789abcdef0123456789abcdef"
    assert bench.device("GET", path, device, target, nonce=nonce).status_code == 200
    assert _error(bench.device("GET", path, device, target, nonce=nonce)) == (401, "nonce_replayed")
    # the device key of one target does not open another target
    other_path = path.replace(target, other_target)
    assert _error(bench.device("GET", other_path, device, other_target)) == (401, "signature_invalid")
    # at most one deploy.auth_refused per target and minute, without any text
    refused = bench.desk.audit("deploy.auth_refused")
    assert [row[5] for row in refused] == [
        {"target": target, "reason": "time_skew"},
        {"target": other_target, "reason": "signature_invalid"},
    ]
    hub.clock.advance(61)
    assert _error(bench.device("GET", path, device, target, key=Device().sig)) == (401, "signature_invalid")
    assert [row[5]["reason"] for row in bench.desk.audit("deploy.auth_refused")][-1] == "signature_invalid"


def test_a_session_is_no_device(bench: Bench) -> None:
    """The device's writes take no session of the hub: a signed request of a member is refused before it is read."""
    scene = bench.desk.scene
    target, device = bench.created()
    proposal, _ = bench.proposal(target, device)
    response = scene.writer.browser.post(f"/v1/deploy-targets/{target}/proposals", json=proposal)
    assert _error(response) == (401, "signature_missing")
    assert bench.rows("SELECT count(*) FROM hub.deploy_entry") == [(0,)]


def test_a_retired_target_takes_nothing_and_stays_readable(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    proposal, text = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code == 201
    assert scene.writer.browser.post(f"/v1/deploy-targets/{target}/retire", json={}).status_code == 200
    assert _error(bench.entries(device, target)) == (404, "not_found")
    later, _ = bench.proposal(target, device)
    assert _error(bench.post_entry("proposal", device, target, later)) == (404, "not_found")
    assert _error(bench.post_entry("status", device, target, bench.status(target, device))) == (404, "not_found")
    signature = bench.signature(target, device, text)
    assert _error(scene.reader.browser.post(f"/v1/deploy-targets/{target}/signatures", json=signature)) == (
        404,
        "not_found",
    )
    member = scene.reader.browser.get(f"/v1/deploy-targets/{target}/entries")
    assert [item["seq"] for item in member.json()["entries"]] == [1]


def test_a_member_of_another_workgroup_neither_signs_nor_reads(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    _proposal, text = bench.proposal(target, device)
    signature = bench.signature(target, device, text)
    stored = scene.stranger.browser.post(f"/v1/deploy-targets/{target}/signatures", json=signature)
    assert _error(stored) == (404, "not_found")
    assert _error(scene.stranger.browser.get(f"/v1/deploy-targets/{target}/entries")) == (404, "not_found")
    assert bench.rows("SELECT count(*) FROM hub.deploy_entry") == [(0,)]


def test_the_rate_limits_per_target(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "anonymous", 1000)
    scene = bench.desk.scene
    target, device = bench.created()
    for _ in range(entries.PER_HOUR["proposal"]):
        proposal, _ = bench.proposal(target, device)
        assert bench.post_entry("proposal", device, target, proposal).status_code == 201
    proposal, text = bench.proposal(target, device)
    limited = bench.post_entry("proposal", device, target, proposal)
    assert _error(limited) == (429, "rate_limited")
    # the hour of the oldest counted proposal, not the anonymous limit of the source (raised here)
    assert int(limited.headers["Retry-After"]) == 3600
    # signatures count per person: another person still signs
    for _ in range(entries.PER_HOUR["signature"]):
        signed = scene.reader.browser.post(
            f"/v1/deploy-targets/{target}/signatures", json=bench.signature(target, device, text)
        )
        assert signed.status_code == 201, signed.text
    over = scene.reader.browser.post(
        f"/v1/deploy-targets/{target}/signatures", json=bench.signature(target, device, text)
    )
    assert _error(over) == (429, "rate_limited")
    other = scene.writer.browser.post(
        f"/v1/deploy-targets/{target}/signatures", json=bench.signature(target, device, text)
    )
    assert other.status_code == 201, other.text
    # an hour later the proposals pass again
    bench.hub.clock.advance(3601)
    proposal, _ = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code == 201


def test_the_reads_of_a_target_are_limited_per_minute(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    # the device's requests are unsigned for the hub's gate: one source sends at most 30 per minute (`anonymous`);
    # here the per-target limit itself is measured from one source
    monkeypatch.setitem(limits.PER_MINUTE, "anonymous", 1000)
    target, device = bench.created()
    other, other_device = bench.created()
    # requests that fail their authentication take nothing of the target's allowance
    for _ in range(5):
        assert _error(bench.device("GET", f"/v1/deploy-targets/{target}/entries", Device(), target))[0] == 401
    for _ in range(limits.DEPLOY_ENTRIES_PER_MINUTE):
        assert bench.entries(device, target).status_code == 200
    limited = bench.entries(device, target)
    assert _error(limited) == (429, "rate_limited")
    assert int(limited.headers["Retry-After"]) >= 1
    # another target keeps its own allowance
    assert bench.entries(other_device, other).status_code == 200


def test_the_exact_requests_of_the_shared_vectors_pass(bench: Bench) -> None:
    """The device's client and the hub agree byte for byte: the vector's target with the vector's keys, then its
    proposal `POST` and its entries `GET`, sent exactly as `contracts/vectors/deploy-mailbox.json` records them."""
    keys = CASES["keys"]
    device = Device(
        sig=ed25519_private(fixed("deploy/device/sig")),
        kem=x25519_private(fixed("deploy/device/kem")),
        reader=x25519_private(fixed("deploy/reader/kem")),
    )
    assert device.key_line == keys["device_key_line"]
    target = CASES["target"]
    bench.created(device=device, target=target)
    # the hub's clock at the time the vectors' device requests were signed
    signed_at = datetime.strptime(vectors.SIGNED_AT, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    bench.hub.clock.advance((signed_at - bench.hub.clock()).total_seconds())
    post = CASES["requests"]["post"]
    sent = bench.hub.anon.post(
        post["path"],
        content=post["body"].encode("ascii"),
        headers={
            "X-Deploy-Time": post["time"],
            "X-Deploy-Nonce": post["nonce"],
            "X-Deploy-Signature": post["signature"],
            "Content-Type": "application/json",
        },
    )
    assert (sent.status_code, sent.json()) == (201, {"seq": 1})
    get = CASES["requests"]["get"]
    read = bench.hub.anon.get(
        get["path"],
        headers={"X-Deploy-Time": get["time"], "X-Deploy-Nonce": get["nonce"], "X-Deploy-Signature": get["signature"]},
    )
    assert read.status_code == 200, read.text
    # after=17 of the vector's path: the one entry has seq 1, so the page is empty and `next` is `after`
    assert read.json() == {"entries": [], "more": False, "next": 17}
    whole = bench.entries(device, target).json()
    assert whole["entries"][0]["entry"] == CASES["entries"]["proposal"]["entry"]
    # the same vector request again is a replay
    again = bench.hub.anon.get(
        get["path"],
        headers={"X-Deploy-Time": get["time"], "X-Deploy-Nonce": get["nonce"], "X-Deploy-Signature": get["signature"]},
    )
    assert _error(again) == (401, "nonce_replayed")
