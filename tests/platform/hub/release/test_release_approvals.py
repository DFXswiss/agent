"""U-HUB-release (ADR-1821 sections 4 to 6): two approvals with distinct approval keys over the device's release text
of the release pull request `staging` -> `main` of DFXswiss/agent are the single merge order; everything else - one
approval, the same key twice, a replayed, foreign, expired, stale or substituted text or proposal, another origin, RP
or no UV, another workgroup, no release grant of `main`, a session, the ordinary merge request route - orders nothing.

Red on the old state: no route; a release grant of `main` alone requested the merge (`POST .../merge-requests`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.errors import HubError
from agent_hub.release import approvals, gate, text
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import ask, grant, hosted_client, local_client, session_client
from tests.platform.hub.release.support import (
    BASE,
    HEAD,
    NUMBER,
    Device,
    approve,
    configure_mailbox,
    enroll,
    facts,
    path,
    release_pull,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.workitems.support import second_wg

pytestmark = pytest.mark.usefixtures("two_keys")


def _merge_requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT origin, base, head_sha, actor_id::text, state FROM hub.merge_request ORDER BY created_at"
    )


def _granted(checkpoints: Checkpoints) -> Any:
    """The scene's writer with a live release grant of `dfxswiss/agent` into `main`."""
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    return writer


def _ready(checkpoints: Checkpoints) -> tuple[Any, Device, str]:
    scene_release(checkpoints)
    writer = _granted(checkpoints)
    _mailbox, device = configure_mailbox(checkpoints)
    return writer, device, release_text(checkpoints.outbox.hub.clock())


def test_two_distinct_keys_of_one_person_order_exactly_one_merge(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    first, second = enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    status, one = approve(checkpoints, writer, device, first, release, seq=seq, proposal_sig=signed)
    assert status == 200, one
    assert (one["pull"], one["count"], one["state"], one["merge_request"]) == (NUMBER, 1, "open", None)
    assert one["request_id"] == text.request_id(release)
    assert _merge_requests(checkpoints) == []
    status, two = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed)
    assert status == 200, two
    assert (two["count"], two["state"]) == (2, "ordered")
    assert len({item["fingerprint"] for item in two["approvals"]}) == 2
    assert {item["person_id"] for item in two["approvals"]} == {writer.id}
    merge = two["merge_request"]
    assert (merge["repo"], merge["number"], merge["base"], merge["head_sha"], merge["origin"], merge["state"]) == (
        "dfxswiss/agent",
        NUMBER,
        "main",
        HEAD,
        "release",
        "queued",
    )
    assert _merge_requests(checkpoints) == [("release", "main", HEAD, writer.id, "queued")]
    listed = error(
        checkpoints.scene.reader.browser.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER})
    )
    assert (listed[0], listed[1]["requests"], listed[1]["target"]) == (200, [two], str(device.target))
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, approvals.AUDIT)]
    assert events == ["approved", "approved", "ordered"]
    for row in audit_rows(checkpoints.outbox.desk, approvals.AUDIT):  # never the text, a signature or a public key
        by = {"written_by"} if row[3]["event"] == "ordered" else set()
        assert set(row[3]) == {"event", "pull", "state", "reason", "count", "fingerprint"} | by
    # a third key changes nothing: the request is ordered
    third = enroll(checkpoints, writer.id)
    status, refused = approve(checkpoints, writer, device, third, release, seq=seq, proposal_sig=signed)
    assert (status, refused["detail"]) == (409, {"reason": "request_ordered"})
    assert len(_merge_requests(checkpoints)) == 1


def test_the_same_key_twice_counts_once_and_a_repetition_changes_nothing(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    signature = key.approve(release)
    status, first = approve(
        checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature
    )
    assert (status, first["count"]) == (200, 1)
    again = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert again == (200, first)  # an idempotent retry
    status, refused = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)
    assert (status, refused["detail"]) == (409, {"reason": "key_used"})  # the same key with a new signature
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]
    assert _merge_requests(checkpoints) == []


def test_a_retry_after_a_lost_reply_answers_the_stored_state_and_orders_once(checkpoints: Checkpoints) -> None:
    """The same signature of the same key for the same request again: `200` with the stored state - the second
    approval's retry answers the same one merge request, also after the facts moved or the text expired - never a
    second count, never `key_used`, no new gesture."""
    writer, device, release = _ready(checkpoints)
    first, second = enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    one, two = first.approve(release), second.approve(release)
    status, opened = approve(checkpoints, writer, device, first, release, seq=seq, proposal_sig=signed, signature=one)
    assert (status, opened["count"]) == (200, 1)
    again = approve(checkpoints, writer, device, first, release, seq=seq, proposal_sig=signed, signature=one)
    assert again == (200, opened)
    status, ordered = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, signature=two)
    assert (status, ordered["state"], ordered["count"]) == (200, "ordered", 2)
    changes: tuple[Callable[[], None], ...] = (
        lambda: None,
        lambda: facts(checkpoints, main="1" * 40),
        lambda: release_pull(checkpoints, state="merged"),  # merged meanwhile: the reply of the order was lost
    )
    for change in changes:
        change()
        retried = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, signature=two)
        assert retried == (200, ordered)
    assert len(_merge_requests(checkpoints)) == 1
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(2,)]
    events = [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, approvals.AUDIT)]
    assert events == ["approved", "approved", "ordered"]


def test_a_retry_of_an_approval_of_a_void_request_answers_it_void(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    signature = key.approve(release)
    assert (
        approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)[0] == 200
    )
    facts(checkpoints, main="1" * 40)
    other = enroll(checkpoints, writer.id)
    assert approve(checkpoints, writer, device, other, release, seq=seq, proposal_sig=signed)[1]["detail"] == {
        "reason": "stale_base"
    }
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed, signature=signature)
    assert (status, body["state"], body["count"], len(body["approvals"])) == (200, "void", 0, 1)


def test_a_single_approval_orders_nothing(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    status, body = approve(checkpoints, writer, device, enroll(checkpoints, writer.id), release)
    assert (status, body["state"], body["merge_request"]) == (200, "open", None)
    assert _merge_requests(checkpoints) == []


def test_two_persons_with_a_key_each_order_the_merge(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    admin = checkpoints.scene.admin
    assert grant(checkpoints, admin.id, base="main", release=True)[0] == 200
    seq, signed = device.propose(release)
    assert (
        approve(checkpoints, writer, device, enroll(checkpoints, writer.id), release, seq=seq, proposal_sig=signed)[0]
        == 200
    )
    status, body = approve(
        checkpoints, admin, device, enroll(checkpoints, admin.id), release, seq=seq, proposal_sig=signed
    )
    assert (status, body["state"]) == (200, "ordered")
    assert _merge_requests(checkpoints) == [("release", "main", HEAD, admin.id, "queued")]


def test_a_replayed_or_foreign_signature_and_a_substituted_text_or_proposal_are_refused(
    checkpoints: Checkpoints,
) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    other = release_text(checkpoints.outbox.hub.clock())  # the same facts, another nonce
    # a signature over another text, replayed for this one
    status, body = approve(checkpoints, writer, device, key, release, signature=key.approve(other))
    assert (status, body["error"]) == (401, "signature_invalid")
    # a signature by another key than the named credential
    stranger = enroll(checkpoints, writer.id)
    status, body = approve(checkpoints, writer, device, key, release, signature=stranger.approve(release))
    assert (status, body["error"]) == (401, "signature_invalid")
    # the text of another entry: the proposal's metadata names another request
    seq, signed = device.propose(other)
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)
    assert (status, body["detail"]) == (409, {"reason": "proposal_mismatch"})
    # a proposal signature of another key, over the right text
    seq, _signed = device.propose(release)
    forger = Device(device.desk, device.wg)
    _seq, forged = forger.propose(release)
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=forged)
    assert (status, body["detail"]) == (409, {"reason": "proposal_mismatch"})
    # an entry that does not exist, and a target of no workgroup's
    status, body = approve(checkpoints, writer, device, key, release, seq=999, proposal_sig=_signed)
    assert (status, body["detail"]) == (409, {"reason": "proposal_unknown"})
    # a text that does not parse (a changed line)
    bad = release.replace("environment prd", "environment stg")
    status, body = approve(checkpoints, writer, device, key, bad, seq=seq, proposal_sig=_signed)
    assert (status, body["error"]) == (400, "request_invalid")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_another_origin_rp_no_user_verification_or_cross_origin_are_refused(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    for signature in (
        key.approve(release, origin="https://evil.example"),
        key.approve(release, rp="evil.example"),
        key.approve(release, flags=0x01),  # user presence only
        key.approve(release, flags=0x45),  # attested data
        key.approve(release, tail=',"crossOrigin":true}'),
        key.approve(release, namespace="dfx-deploy-stg"),
    ):
        status, body = approve(checkpoints, writer, device, key, release, signature=signature)
        assert (status, body["error"]) == (401, "signature_invalid")
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_request") == [(0,)]


def test_an_unknown_retired_or_foreign_credential_is_refused(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    admins = enroll(checkpoints, checkpoints.scene.admin.id)
    status, body = approve(checkpoints, writer, device, admins, release)
    assert (status, body["error"]) == (400, "credential_invalid")
    mine = enroll(checkpoints, writer.id)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.approval_passkey SET retired_at = now() WHERE credential_id = %s", mine.credential
    )
    status, body = approve(checkpoints, writer, device, mine, release)
    assert (status, body["error"]) == (400, "credential_invalid")


def test_only_a_live_release_grant_of_main_in_this_workgroup_may_approve(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    _mailbox, device = configure_mailbox(checkpoints)
    release = release_text(checkpoints.outbox.hub.clock())
    key = enroll(checkpoints, writer.id)
    no_grant = (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    assert approve(checkpoints, writer, device, key, release) == no_grant
    assert grant(checkpoints, writer.id, base="develop")[0] == 200  # a develop grant only
    assert approve(checkpoints, writer, device, key, release) == no_grant
    assert grant(checkpoints, writer.id, base="staging", release=True)[0] == 200  # a release grant of staging
    assert approve(checkpoints, writer, device, key, release) == no_grant
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200
    revoke = f"/v1/workgroups/{checkpoints.scene.wg}/merge-grants/{made['id']}/revoke"
    assert error(checkpoints.scene.admin.browser.post(revoke, json={}))[0] == 200
    assert approve(checkpoints, writer, device, key, release) == no_grant  # revoked
    # a reader holds no wg:write
    reader = checkpoints.scene.reader
    assert approve(checkpoints, reader, device, enroll(checkpoints, reader.id), release)[0] == 403


def test_another_workgroup_sees_and_approves_nothing(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key, second = enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    assert approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)[0] == 200
    other = second_wg(checkpoints.outbox.desk, writer)  # the writer may write there, but holds no grant there
    no_grant = (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    assert approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, wg=other) == no_grant
    # with a release grant there, the target and its entries of the first workgroup are unknown there
    manage = {"person_id": checkpoints.scene.admin.id}
    error(checkpoints.scene.admin.browser.post(f"/v1/orgs/{checkpoints.scene.org}/merge-managers", json=manage))
    body = {"person_id": writer.id, "repo": "DFXswiss/agent", "base": "main", "release": True}
    assert error(checkpoints.scene.admin.browser.post(f"/v1/workgroups/{other}/merge-grants", json=body))[0] == 200
    status, refused = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed, wg=other)
    assert (status, refused["detail"]) == (409, {"reason": "target_untrusted"})  # not the bound target there
    listed = error(writer.browser.get(path(checkpoints, other), params={"repo": "DFXswiss/agent", "number": NUMBER}))
    assert (listed[0], listed[1]["requests"]) == (200, [])
    assert listed[1]["target"] is None  # the bound target is the other workgroup's
    assert _merge_requests(checkpoints) == []


def test_a_session_never_approves_and_the_local_agent_cannot_either(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    # an approval is the person's WebAuthn get() in the browser (`agents.scope.EXCEPTIONS`): no agent gives one - a
    # session's, the hosted orchestrator's and a local one alike (ADR-1750 parity)
    for client in (
        session_client(checkpoints, writer.id),
        hosted_client(checkpoints, writer.id),
        local_client(checkpoints, writer.id),
    ):
        status, body = approve(checkpoints, client, device, key, release)
        assert status == 403, body
    # the handler's own rule for a session, behind the gate (`approvals.approve`)
    with checkpoints.outbox.hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        approvals.approve(
            connection,
            UUID(writer.id),
            UUID(str(checkpoints.scene.wg)),
            approvals.Approval(device.target, 1, release, "x", key.credential_id, "x"),
            now=checkpoints.outbox.hub.clock(),
            rp=gate.relying_of(checkpoints.outbox.hub.config),
            root_key=checkpoints.outbox.hub.config.platform_root_key,
            session=True,
        )
    assert refused.value.code == "mode_needs_instruction"
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_an_expired_or_stale_request_is_void_and_never_counts_again(checkpoints: Checkpoints) -> None:
    writer, device, release = _ready(checkpoints)
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    first, second = enroll(checkpoints, writer.id), enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    assert approve(checkpoints, writer, device, first, release, seq=seq, proposal_sig=signed)[0] == 200
    facts(checkpoints, main="1" * 40)  # main moved
    status, body = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed)
    assert (status, body["detail"]) == (409, {"reason": "stale_base"})
    assert desk.rows("SELECT state, reason FROM hub.release_request") == [("void", "stale_base")]
    listed = checkpoints.scene.reader.browser.get(
        path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER}
    )
    assert listed.json()["requests"][0]["reason"] == "stale_base"
    facts(checkpoints)  # main back: the void request never counts again
    status, body = approve(checkpoints, writer, device, second, release, seq=seq, proposal_sig=signed)
    assert (status, body["detail"]) == (409, {"reason": "request_void"})
    assert desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]  # kept (E-66)
    assert [row[3]["event"] for row in audit_rows(desk, approvals.AUDIT)] == ["approved", "void"]
    # each moved fact refuses a new text
    changes: tuple[tuple[Callable[[], None], str], ...] = (
        (lambda: release_pull(checkpoints, head="2" * 40), "stale_head"),
        (lambda: facts(checkpoints, head="2" * 40), "stale_head"),
        (lambda: facts(checkpoints, tree="3" * 40), "stale_tree"),
        (lambda: facts(checkpoints, parents=(HEAD, BASE)), "stale_tree"),
        (lambda: facts(checkpoints, parents=None), "stale_tree"),
        (lambda: release_pull(checkpoints, state="closed"), "not_open"),
        (lambda: release_pull(checkpoints, branch="develop"), "not_open"),
        (lambda: facts(checkpoints, read_at=hub.clock().replace(year=2025)), "facts_missing"),
    )
    for change, reason in changes:
        scene_release(checkpoints)
        change()
        fresh = release_text(hub.clock())
        status, body = approve(checkpoints, writer, device, first, fresh)
        assert (status, body["detail"]) == (409, {"reason": reason}), reason
    scene_release(checkpoints)
    # expiry: the text runs out
    short = release_text(hub.clock(), hours=1)
    seq, signed = device.propose(short)
    assert approve(checkpoints, writer, device, first, short, seq=seq, proposal_sig=signed)[0] == 200
    hub.clock.advance(3600)
    facts(checkpoints)
    status, body = approve(checkpoints, writer, device, second, short, seq=seq, proposal_sig=signed)
    assert (status, body["detail"]) == (409, {"reason": "expired"})
    assert _merge_requests(checkpoints) == []


def test_the_ordinary_route_refuses_every_request_into_main_whatever_grant(checkpoints: Checkpoints) -> None:
    writer = _granted(checkpoints)
    release_pull(checkpoints)
    refused = (403, {"error": "forbidden", "detail": {"reason": "release_approval_required"}})
    assert ask(checkpoints, writer, NUMBER, base="main", head_sha=HEAD) == refused
    assert ask(checkpoints, writer, NUMBER, base="MAIN", head_sha=HEAD) == refused
    assert ask(checkpoints, writer, NUMBER, base="main", head_sha=HEAD, repo="dfxswiss/AGENT") == refused
    assert _merge_requests(checkpoints) == []
    assert text.governs("DFXswiss/agent", "Main")
    assert not text.governs("dfxswiss/app", "main")


def test_an_unknown_or_retired_target_never_authorizes(checkpoints: Checkpoints) -> None:
    """The bound target ID without its row in the mailbox, or retired: no device key, so `target_untrusted`."""
    writer, device, release = _ready(checkpoints)
    key = enroll(checkpoints, writer.id)
    seq, signed = device.propose(release)
    device.retire()
    status, body = approve(checkpoints, writer, device, key, release, seq=seq, proposal_sig=signed)
    assert (status, body["detail"]) == (409, {"reason": "target_untrusted"})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_the_list_needs_wg_read_and_names_only_this_repository(checkpoints: Checkpoints) -> None:
    scene_release(checkpoints)
    reader = checkpoints.scene.reader.browser
    status, body = error(reader.get(path(checkpoints), params={"repo": "DFXswiss/agent", "number": NUMBER}))
    assert (status, body["requests"], body["target"]) == (200, [], None)
    status, body = error(reader.get(path(checkpoints), params={"repo": "DFXswiss/app", "number": NUMBER}))
    assert (status, body["error"]) == (400, "request_invalid")
