"""U-HUB-release (ADR-1821 section 2 as amended on 2026-12-26): a person approves a release with the passkey they sign
in with. The hub verifies and counts it with the public key it already holds: no registration, no row in either passkey
table, and the sign-in with the same credential goes on, its counter included. A removed sign-in passkey approves
nothing and stops counting; everything else the gate asks for - the allowlist of the device, a live release grant, a
person in the browser - holds as for a dedicated approval passkey, which keeps working.

The barrier in honest code, the direction approval: the assertion of a sign-in or of a fresh proof is no approval (the
other direction: `tests/platform/hub/auth/test_approval_keys.py`).

Red on the old state: an approval with a sign-in passkey was `credential_invalid`."""

from __future__ import annotations

import secrets
from typing import Any

import pytest

from agent_core.passkey.certificate import build_statement, statement_challenge
from agent_core.signing import b64url_encode
from agent_hub.merging import requests
from agent_hub.release import gate
from tests.platform.hub.auth.authenticator import Account, FakeBrowser, FakeCredential
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import grant, hosted_client, local_client, session_client
from tests.platform.hub.release.support import (
    HEAD,
    NUMBER,
    Authenticator,
    Device,
    approve,
    configure_mailbox,
    enroll,
    path,
    release_text,
    remove_sign_in,
    scene_release,
    sign_in_key,
    withdraw,
)

OFF_CURVE = b"\x04" + bytes.fromhex("ab" * 64)
"""65 bytes beginning with 04, as the CHECK of the table asks for, that are no point of P-256."""


def _ready(checkpoints: Checkpoints) -> tuple[Any, Device, str]:
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _mailbox, device = configure_mailbox(checkpoints)
    return writer, device, release_text(checkpoints.outbox.hub.clock())


def _refusal(checkpoints: Checkpoints) -> str | None:
    """The executor's check of the ordered request right before its write."""
    hub = checkpoints.outbox.hub
    gate.relying(hub.config)
    with hub.pool.connection() as connection:
        [row] = connection.execute(
            f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE origin = 'release' AND state = 'queued'"
        ).fetchall()
        return gate.check_merge(connection, row, hub.clock())


def _shown(checkpoints: Checkpoints) -> tuple[int, Any]:
    """The count and the reason the release page reads of the newest request."""
    asked = {"repo": "DFXswiss/agent", "number": NUMBER}
    status, body = error(checkpoints.scene.writer.browser.get(path(checkpoints), params=asked))
    assert status == 200, body
    return body["requests"][0]["count"], body["requests"][0].get("reason")


def _counts(checkpoints: Checkpoints, *tables: str) -> list[int]:
    return [int(checkpoints.outbox.desk.rows(f"SELECT count(*) FROM hub.{table}")[0][0]) for table in tables]


def _nothing_stored(checkpoints: Checkpoints) -> bool:
    return _counts(checkpoints, "release_request", "release_approval", "merge_request") == [0, 0, 0]


def test_the_sign_in_passkey_alone_orders_the_merge(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id)
    desk = checkpoints.outbox.desk
    kept = desk.rows("SELECT * FROM hub.passkey")
    seq, signed = device.propose(release)
    signature = key.approve(release)
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert (status, body["state"], body["count"], len(body["approvals"])) == (200, "ordered", 1, 1)
    assert desk.rows("SELECT base, head_sha, actor_id::text, state FROM hub.merge_request") == [
        ("main", HEAD, writer.id, "queued")
    ]
    assert _refusal(checkpoints) is None
    assert _shown(checkpoints) == (1, None)
    # nothing was registered, copied or touched: the one row of the sign-in passkey as it was
    assert desk.rows("SELECT * FROM hub.passkey") == kept
    assert _counts(checkpoints, "approval_passkey") == [0]
    # a retry after a lost reply answers the same order
    again = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert again == (200, body)
    assert _counts(checkpoints, "release_approval", "merge_request") == [1, 1]


def test_a_passkey_used_long_ago_is_reached_named_and_approves(checkpoints: Checkpoints) -> None:
    """The allowlisted passkey may be the one used longest ago of more than 20: the list reaches it, `first` puts it in
    front of the ten a page of the web client reads, and it approves."""
    writer, device, release = _ready(checkpoints)
    old = sign_in_key(checkpoints, writer.id)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.passkey SET last_used_at = last_used_at - interval '1 year' WHERE credential_id = %s",
        old.credential,
    )
    for _ in range(24):  # beside the passkey the writer signed in with
        sign_in_key(checkpoints, writer.id, allowlisted=False)
    name, route = b64url_encode(old.credential), "/v1/me/approval-passkeys"
    listed = [str(key["credential_id"]) for key in writer.browser.get(route).json()["sign_in_passkeys"]]
    assert (len(listed), listed[-1]) == (26, name)
    ten = writer.browser.get(f"{route}?limit=10").json()
    assert [key["credential_id"] for key in ten["sign_in_passkeys"]] == listed[:10]
    paged, after = listed[:10], ten["next_after"]
    while after is not None:
        page = writer.browser.get(f"{route}?limit=10&after={after}").json()
        paged, after = paged + [key["credential_id"] for key in page["sign_in_passkeys"]], page["next_after"]
    assert paged == listed
    chosen = writer.browser.get(f"{route}?limit=10&first={name}").json()["sign_in_passkeys"]
    assert (len(chosen), chosen[0]["credential_id"]) == (10, name)
    assert approve(checkpoints, writer, device, old, release)[1]["state"] == "ordered"
    assert _refusal(checkpoints) is None


def test_the_sign_in_with_the_same_credential_goes_on_after_the_approval(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key, desk = sign_in_key(checkpoints, writer.id), checkpoints.outbox.desk
    browser = FakeBrowser(checkpoints.outbox.hub)
    held = FakeCredential(key.credential, key.key, b"", secrets.token_bytes(32))
    browser.authenticator.credentials[key.credential] = held
    account = Account(writer.id, key.credential, writer.identity, b"", b"")
    counter = "SELECT sign_count FROM hub.passkey WHERE credential_id = %s"
    assert browser.login(account).response["user_id"] == writer.id
    key.counter = held.counter
    assert approve(checkpoints, writer, device, key, release)[1]["state"] == "ordered"
    # the approval leaves the stored counter, and the next sign-in brings a higher one
    assert desk.rows(counter, key.credential) == [(1,)]
    assert key.counter == 2
    held.counter = key.counter
    assert browser.login(account).response["user_id"] == writer.id
    assert desk.rows(counter, key.credential) == [(3,)]
    assert _refusal(checkpoints) is None


def test_a_removed_one_approves_nothing(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id)
    remove_sign_in(checkpoints, key)
    status, body = approve(checkpoints, writer, device, key, release)
    assert (status, body["error"]) == (400, "credential_invalid")
    assert _nothing_stored(checkpoints)


def test_an_approval_stops_counting_once_its_passkey_is_removed(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id)
    assert approve(checkpoints, writer, device, key, release)[1]["state"] == "ordered"
    assert _refusal(checkpoints) is None
    remove_sign_in(checkpoints, key)
    assert _refusal(checkpoints) == "release_unapproved"
    assert _shown(checkpoints) == (0, "key_retired")
    assert _counts(checkpoints, "release_approval") == [1]  # kept (E-66)


def test_a_stored_key_that_is_no_point_of_the_curve_approves_nothing(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id)
    checkpoints.outbox.desk.execute("UPDATE hub.passkey SET public_key = %s", OFF_CURVE)
    status, body = approve(checkpoints, writer, device, key, release)
    assert (status, body["error"]) == (400, "credential_invalid")
    assert _nothing_stored(checkpoints)


def test_another_persons_sign_in_passkey_is_refused(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    theirs = sign_in_key(checkpoints, checkpoints.scene.admin.id)
    status, body = approve(checkpoints, writer, device, theirs, release)
    assert (status, body["error"]) == (400, "credential_invalid")
    assert _nothing_stored(checkpoints)


def test_a_person_without_a_release_grant_is_refused(checkpoints: Checkpoints) -> None:
    _writer, device, release = _ready(checkpoints)
    admin = checkpoints.scene.admin  # may write in the workgroup, but holds no grant
    answer = approve(checkpoints, admin, device, sign_in_key(checkpoints, admin.id), release)
    assert answer == (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    assert _nothing_stored(checkpoints)


def test_the_allowlist_of_the_device_still_decides(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id, allowlisted=False)
    status, body = approve(checkpoints, writer, device, key, release)
    assert (status, body["detail"]) == (403, {"reason": "key_not_allowlisted"})
    assert _nothing_stored(checkpoints)
    listed = sign_in_key(checkpoints, writer.id)
    assert approve(checkpoints, writer, device, listed, release)[1]["state"] == "ordered"
    withdraw(listed)
    assert _refusal(checkpoints) == "release_unapproved"
    assert _shown(checkpoints) == (0, "key_not_allowlisted")


def test_no_session_and_no_agent_approves_with_it(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = sign_in_key(checkpoints, writer.id)
    for client in (
        session_client(checkpoints, writer.id),
        hosted_client(checkpoints, writer.id),
        local_client(checkpoints, writer.id),
    ):
        status, body = approve(checkpoints, client, device, key, release)
        assert status == 403, body
    assert _nothing_stored(checkpoints)


def test_the_assertion_of_a_sign_in_or_of_a_fresh_proof_is_no_approval(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key, hub = sign_in_key(checkpoints, writer.id), checkpoints.outbox.hub
    statement = build_statement(
        origin=key.origin,
        session_public_key=Authenticator(key.rp, key.origin).point,
        hub_value=secrets.token_bytes(32),
        expires=int(hub.clock().timestamp()) + 3600,
    )
    for challenge in (statement_challenge(statement), secrets.token_bytes(32)):  # `login/begin`, `me/recovery/begin`
        signature = key.approve(release, challenge=challenge)
        status, body = approve(checkpoints, writer, device, key, release, signature=signature)
        assert (status, body["error"]) == (401, "signature_invalid")
    assert _nothing_stored(checkpoints)
    assert approve(checkpoints, writer, device, key, release)[1]["state"] == "ordered"  # the same credential


@pytest.mark.usefixtures("two_keys")
def test_a_sign_in_passkey_and_a_dedicated_one_count_side_by_side(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    own, dedicated = sign_in_key(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    status, body = approve(checkpoints, writer, device, dedicated, release, seq=seq, proposal_sig=signed)
    assert (status, body["state"], body["count"]) == (200, "open", 1)
    status, body = approve(checkpoints, writer, device, own, release, seq=seq, proposal_sig=signed)
    assert (status, body["state"], body["count"]) == (200, "ordered", 2)
    assert _refusal(checkpoints) is None
    remove_sign_in(checkpoints, own)
    assert _refusal(checkpoints) == "release_unapproved"
    assert _shown(checkpoints) == (1, "key_retired")
