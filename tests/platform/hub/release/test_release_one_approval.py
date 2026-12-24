"""U-HUB-release (ADR-1821, ADR-758 correction of 2026-12-21): the live threshold - one valid approval with one
allowlisted approval key is the merge order. The other suites of this directory raise the threshold to two
(`two_keys`) to test how a request collects several approvals.

Red on the old state: the first approval left the request open and ordered nothing."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.merging import requests
from agent_hub.release import approvals, gate, trust
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import grant
from tests.platform.hub.release.support import (
    HEAD,
    Device,
    approve,
    configure_mailbox,
    enroll,
    facts,
    fingerprint_of,
    release_text,
    scene_release,
    withdraw,
)
from tests.platform.hub.tasks.support import audit_rows


def _ready(checkpoints: Checkpoints) -> tuple[Any, Device, str]:
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _mailbox, device = configure_mailbox(checkpoints)
    return writer, device, release_text(checkpoints.outbox.hub.clock())


def _merges(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows("SELECT origin, base, head_sha, actor_id::text, state FROM hub.merge_request")


def test_one_approval_orders_exactly_one_merge(checkpoints: Checkpoints) -> None:
    assert gate.REQUIRED == 1
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    signature = key.approve(release)
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert (status, body["state"], body["count"], len(body["approvals"])) == (200, "ordered", 1, 1)
    assert (body["merge_request"]["origin"], body["merge_request"]["head_sha"]) == ("release", HEAD)
    assert _merges(checkpoints) == [("release", "main", HEAD, writer.id, "queued")]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, approvals.AUDIT)]
    assert events == ["approved", "ordered"]
    # a retry after a lost reply answers the same order; a further key changes nothing
    again = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert again == (200, body)
    other = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, other, release, seq=seq, proposal_sig=signed)
    assert (status, refused["detail"]) == (409, {"reason": "request_ordered"})
    assert len(_merges(checkpoints)) == 1


def test_the_executor_takes_the_one_approval_and_refuses_it_once_withdrawn(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    assert approve(checkpoints, writer, device, key, release)[1]["state"] == "ordered"
    assert _refusal(checkpoints) is None
    withdraw(key)
    assert _refusal(checkpoints) == "release_unapproved"


def test_an_order_without_the_trust_or_its_delivered_entry_is_refused(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, key, release, deliver=False)
    assert (status, refused["detail"]) == (409, {"reason": "signature_undelivered"})
    assert _merges(checkpoints) == []
    assert approve(checkpoints, writer, device, key, release)[1]["state"] == "ordered"
    assert _refusal(checkpoints) is None
    kept = trust.current()
    trust.install(None)
    assert _refusal(checkpoints) == "release_untrusted"
    trust.install(kept)
    # the mailbox holds the entry of this request only: under another request ID it is not delivered
    checkpoints.outbox.desk.execute("UPDATE hub.release_request SET request_id = %s", "0" * 64)
    assert _refusal(checkpoints) == "release_unapproved"


def test_two_first_approvals_at_once_order_one_merge(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    keys = [enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)]
    seq, signed = device.propose(release)
    signatures = [key.approve(release) for key in keys]
    for key in keys:
        device.deliver(release, fingerprint_of(key), writer.id)

    def give(at: int) -> tuple[int, Any]:
        return approve(
            checkpoints,
            writer,
            device,
            keys[at],
            release,
            seq=seq,
            proposal_sig=signed,
            signature=signatures[at],
            deliver=False,
        )

    with ThreadPoolExecutor(2) as pool:
        answers = sorted(pool.map(give, range(2)), key=lambda answer: answer[0])
    assert [status for status, _body in answers] == [200, 409]
    assert (answers[0][1]["state"], answers[1][1]["detail"]) == ("ordered", {"reason": "request_ordered"})
    assert len(_merges(checkpoints)) == 1


@pytest.mark.parametrize(
    ("wrong", "refused"),
    [
        ("unlisted", (403, "forbidden", {"reason": "key_not_allowlisted"})),
        ("retired", (400, "credential_invalid", None)),
        ("foreign_text", (401, "signature_invalid", None)),
        ("moved_main", (409, "conflict", {"reason": "stale_base"})),
    ],
)
def test_an_approval_that_does_not_hold_orders_nothing(
    checkpoints: Checkpoints, wrong: str, refused: tuple[int, str, dict[str, str] | None]
) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id, allowlisted=wrong != "unlisted")
    signature = None
    if wrong == "retired":
        checkpoints.outbox.desk.execute("UPDATE hub.approval_passkey SET retired_at = now()")
    elif wrong == "foreign_text":
        signature = key.approve(release_text(checkpoints.outbox.hub.clock(), hours=3))
    elif wrong == "moved_main":
        facts(checkpoints, main="1" * 40)
    status, body = approve(checkpoints, writer, device, key, release, signature=signature)
    assert (status, body["error"], body.get("detail")) == refused
    assert _merges(checkpoints) == []


def _refusal(checkpoints: Checkpoints) -> str | None:
    """The executor's check of the ordered request right before its write."""
    hub = checkpoints.outbox.hub
    gate.relying(hub.config)
    with hub.pool.connection() as connection:
        [row] = connection.execute(
            f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE origin = 'release' AND state = 'queued'"
        ).fetchall()
        return gate.check_merge(connection, row, hub.clock())
