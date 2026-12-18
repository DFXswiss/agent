"""U-HUB-merging (ADR-1684): two-key release approvals.

A person approves exactly one head of a pull request into a release base with an approval passkey of ADR-849 section 5:
a WebAuthn assertion over the SSHSIG blob of the release text in the namespace `dfx-release`, made here by a software
P-256 key. The routes take only an active passkey of the caller, a person with an open release grant, a release base
and exactly the head the hub's reader keeps; the executor merges into a release base only with two valid approvals of
distinct passkeys of exactly the pinned head - two keys of one person count, a revoked grant or a retired key no
longer does, and an approval of an older head never counts after a push."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.merging import executor, policy, release_approvals
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.approvals_support import Passkey, approvals, approvals_path, approve
from tests.platform.hub.merging.support import (
    HEAD,
    REPO,
    Engine,
    Writer,
    ask,
    grant,
    grants_path,
    pull,
    session_client,
    set_pull,
)
from tests.platform.hub.tasks.support import audit_rows

NEW_HEAD = "e" * 40


def released(checkpoints: Checkpoints, number: int, *people: str) -> None:
    """Pull request `number` open into `main` (created on first use) and a release grant of each person for `main`."""
    desk = checkpoints.outbox.desk
    if not desk.rows("SELECT 1 FROM hub.core_pull WHERE org_id = %s AND number = %s", desk.org, number):
        pull(checkpoints, number, base="main")
    for person in people:
        if not desk.rows("SELECT 1 FROM hub.merge_grant WHERE person_id = %s AND base = 'main'", person):
            assert grant(checkpoints, person, base="main", release=True)[0] == 200


def test_an_approval_is_stored_counted_audited_and_listed(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    released(checkpoints, 101, scene_.writer.id)
    key = Passkey(checkpoints, scene_.writer.id)
    status, body = approve(checkpoints, scene_.writer, key.body(101))
    assert status == 200, body
    assert (body["valid"], body["required"]) == (1, 2)
    approval = body["approval"]
    assert (approval["repo"], approval["number"], approval["base"], approval["head_sha"]) == (
        "dfxswiss/agent",
        101,
        "main",
        HEAD,
    )
    assert (approval["credential_id"], approval["approved_by"]) == (key.credential_id, scene_.writer.id)
    [row] = audit_rows(desk, release_approvals.AUDIT)
    assert row[3] == {"passkey_id": key.credential_id}
    status, listed = approvals(checkpoints, scene_.reader, 101)
    assert status == 200, listed
    assert listed["message"] == release_approvals.message(REPO, 101, "main", HEAD).decode("ascii")
    assert (listed["namespace"], listed["base"], listed["head_sha"], listed["state"]) == (
        "dfx-release",
        "main",
        HEAD,
        "open",
    )
    assert (listed["release"], listed["valid"], listed["required"], listed["cut"]) == (True, 1, 2, False)
    assert [(item["id"], item["counts"]) for item in listed["approvals"]] == [(approval["id"], True)]


def test_the_message_is_exactly_the_release_text() -> None:
    assert release_approvals.message("DFXswiss/Agent", 7, "main", "a" * 40) == (
        b"dfx-release-approval/v1\nrepo dfxswiss/agent\npull 7\nbase main\nhead " + b"a" * 40 + b"\n"
    )


def test_the_same_approval_again_changes_nothing(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    released(checkpoints, 102, scene_.writer.id)
    key = Passkey(checkpoints, scene_.writer.id)
    first = approve(checkpoints, scene_.writer, key.body(102))
    again = approve(checkpoints, scene_.writer, key.body(102))  # a fresh assertion of the same passkey and head
    assert first[0] == again[0] == 200
    assert again[1] == first[1]
    assert len(audit_rows(desk, release_approvals.AUDIT)) == 1
    assert desk.rows("SELECT count(*) FROM hub.release_approval") == [(1,)]


def test_only_a_release_base_and_a_known_repository(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    pull(checkpoints, 103)  # into develop
    key = Passkey(checkpoints, scene_.writer.id)
    assert approve(checkpoints, scene_.writer, key.body(103, base="develop")) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/base"]}},
    )
    other = {**key.body(103), "repo": "dfxswiss/other"}
    assert approve(checkpoints, scene_.writer, other)[1]["detail"] == {"pointers": ["/repo"]}
    assert approvals(checkpoints, scene_.reader, 103, repo="dfxswiss/other")[1]["detail"] == {"pointers": ["/repo"]}


def test_the_head_base_and_state_must_be_the_readers(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 104, scene_.writer.id)
    key = Passkey(checkpoints, scene_.writer.id)
    assert approve(checkpoints, scene_.writer, key.body(104, head=NEW_HEAD)) == (
        409,
        {"error": "conflict", "detail": {"reason": "stale_head"}},
    )
    assert approve(checkpoints, scene_.writer, key.body(104, base="staging"))[1]["detail"] == {
        "reason": "base_mismatch"
    }
    set_pull(checkpoints, 104, state="closed")
    assert approve(checkpoints, scene_.writer, key.body(104))[1]["detail"] == {"reason": "not_open"}
    assert approve(checkpoints, scene_.writer, key.body(999)) == (404, {"error": "not_found"})
    assert approvals(checkpoints, scene_.reader, 999) == (404, {"error": "not_found"})


def test_a_foreign_retired_or_unknown_passkey_is_forbidden(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 105, scene_.writer.id, scene_.admin.id)
    foreign = Passkey(checkpoints, scene_.admin.id)
    assert approve(checkpoints, scene_.writer, foreign.body(105)) == (403, {"error": "forbidden"})
    retired = Passkey(checkpoints, scene_.writer.id)
    retired.retire()
    assert approve(checkpoints, scene_.writer, retired.body(105)) == (403, {"error": "forbidden"})
    unknown = Passkey(checkpoints, scene_.writer.id, stored=False)
    assert approve(checkpoints, scene_.writer, unknown.body(105)) == (403, {"error": "forbidden"})
    bad = {**unknown.body(105), "credential_id": "AQID="}
    assert approve(checkpoints, scene_.writer, bad, extensions=NOT_CONTRACT)[0] == 400
    padded = {**unknown.body(105), "credential_id": "AQJ"}  # base64url, but not the canonical form of its bytes
    assert approve(checkpoints, scene_.writer, padded) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/credential_id"]}},
    )


def test_without_a_release_grant_nothing_is_approved(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 106)
    assert grant(checkpoints, scene_.writer.id)[0] == 200  # a grant for develop is no release grant
    key = Passkey(checkpoints, scene_.writer.id)
    assert approve(checkpoints, scene_.writer, key.body(106)) == (
        403,
        {"error": "forbidden", "detail": {"reason": "no_grant"}},
    )
    assert error(scene_.reader.browser.post(approvals_path(checkpoints), json=key.body(106)))[0] == 403


def test_a_bad_signature_or_another_namespace_is_refused(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 107, scene_.writer.id)
    key = Passkey(checkpoints, scene_.writer.id)
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/signature"]}})
    text = release_approvals.message(REPO, 107, "main", HEAD)
    deploy = {**key.body(107), "signature": key.sign(text, namespace=sshsig.NS_PRD)}
    assert approve(checkpoints, scene_.writer, deploy) == refused
    other_text = {**key.body(107), "signature": key.sign(release_approvals.message(REPO, 108, "main", HEAD))}
    assert approve(checkpoints, scene_.writer, other_text) == refused
    assert approve(checkpoints, scene_.writer, {**key.body(107), "signature": "not armored"}) == refused
    other_key = {**key.body(107), "signature": Passkey(checkpoints, scene_.writer.id).sign(text)}
    assert approve(checkpoints, scene_.writer, other_key) == refused
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]


def test_a_session_never_approves(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 109, scene_.admin.id)
    key = Passkey(checkpoints, scene_.admin.id)
    agent = session_client(checkpoints, scene_.admin.id)
    assert approve(checkpoints, agent, key.body(109)) == (403, {"error": "mode_needs_instruction"})


def test_an_approval_of_an_old_head_does_not_count_after_a_push(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 110, scene_.writer.id)
    first, second = Passkey(checkpoints, scene_.writer.id), Passkey(checkpoints, scene_.writer.id)
    assert approve(checkpoints, scene_.writer, first.body(110))[1]["valid"] == 1
    assert approve(checkpoints, scene_.writer, second.body(110))[1]["valid"] == 2
    set_pull(checkpoints, 110, head_sha=NEW_HEAD)
    status, listed = approvals(checkpoints, scene_.reader, 110)
    assert (status, listed["head_sha"], listed["valid"], listed["approvals"]) == (200, NEW_HEAD, 0, [])
    assert approve(checkpoints, scene_.writer, first.body(110, head=NEW_HEAD))[1]["valid"] == 1


def test_the_list_marks_what_no_longer_counts_and_cuts_after_its_cap(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_ = checkpoints.scene
    released(checkpoints, 111, scene_.writer.id)
    kept, retired = Passkey(checkpoints, scene_.writer.id), Passkey(checkpoints, scene_.writer.id)
    approve(checkpoints, scene_.writer, kept.body(111))
    checkpoints.outbox.hub.clock.advance(1)
    approve(checkpoints, scene_.writer, retired.body(111))
    retired.retire()
    listed = approvals(checkpoints, scene_.reader, 111)[1]
    assert [(item["credential_id"], item["counts"]) for item in listed["approvals"]] == [
        (retired.credential_id, False),
        (kept.credential_id, True),
    ]
    assert listed["valid"] == 1
    monkeypatch.setattr(release_approvals, "SHOWN", 1)
    cut = approvals(checkpoints, scene_.reader, 111)[1]
    assert (len(cut["approvals"]), cut["cut"], cut["valid"]) == (1, True, 1)


# --- the executor ---


def queued_release(checkpoints: Checkpoints, number: int, engine: Engine) -> str:
    """A queued request of the writer for pull request `number` into `main`."""
    policy.configure(assessor=engine)
    released(checkpoints, number, checkpoints.scene.writer.id)
    status, body = ask(checkpoints, checkpoints.scene.writer, number, base="main")
    assert status == 200, body
    return str(body["id"])


def run(checkpoints: Checkpoints, engine: Engine, writer: Writer) -> int:
    hub = checkpoints.outbox.hub
    return executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)


def state(checkpoints: Checkpoints, ident: str) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request WHERE id = %s", ident)
    return tuple(row)


@pytest.mark.parametrize("given", [0, 1])
def test_a_release_merge_with_fewer_than_two_approvals_is_refused(checkpoints: Checkpoints, given: int) -> None:
    engine, writer = Engine(), Writer()
    ident = queued_release(checkpoints, 120 + given, engine)
    for _ in range(given):
        approve(
            checkpoints, checkpoints.scene.writer, Passkey(checkpoints, checkpoints.scene.writer.id).body(120 + given)
        )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("refused", "release_approvals_missing")
    assert writer.calls == []


def test_two_keys_of_one_person_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    person = checkpoints.scene.writer
    ident = queued_release(checkpoints, 123, engine)
    for key in (Passkey(checkpoints, person.id), Passkey(checkpoints, person.id)):
        assert approve(checkpoints, person, key.body(123))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None)
    assert writer.calls == [(ident, HEAD, "squash")]


def two_persons(checkpoints: Checkpoints, number: int) -> tuple[Passkey, Passkey]:
    scene_ = checkpoints.scene
    released(checkpoints, number, scene_.writer.id, scene_.admin.id)
    keys = Passkey(checkpoints, scene_.writer.id), Passkey(checkpoints, scene_.admin.id)
    assert approve(checkpoints, scene_.writer, keys[0].body(number))[0] == 200
    assert approve(checkpoints, scene_.admin, keys[1].body(number))[1]["valid"] == 2
    return keys


def test_two_persons_merge(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued_release(checkpoints, 124, engine)
    two_persons(checkpoints, 124)
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None)


def test_a_revoked_grant_drops_its_approval(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued_release(checkpoints, 125, engine)
    two_persons(checkpoints, 125)
    desk = checkpoints.outbox.desk
    [(grant_id,)] = desk.rows(
        "SELECT id::text FROM hub.merge_grant WHERE person_id = %s AND base = 'main'", checkpoints.scene.admin.id
    )
    assert (
        error(checkpoints.scene.admin.browser.post(f"{grants_path(checkpoints)}/{grant_id}/revoke", json={}))[0] == 200
    )
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("refused", "release_approvals_missing")
    assert writer.calls == []


def test_a_retired_passkey_drops_its_approval(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    ident = queued_release(checkpoints, 126, engine)
    keys = two_persons(checkpoints, 126)
    keys[1].retire()
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("refused", "release_approvals_missing")


def test_an_approver_who_left_the_organization_no_longer_counts(checkpoints: Checkpoints) -> None:
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    two_persons(checkpoints, 127)
    org, wg = UUID(str(desk.org)), UUID(str(desk.wg))
    with hub.pool.connection() as connection:
        count = release_approvals.valid(
            connection, org=org, wg=wg, repo="dfxswiss/agent", number=127, base="main", head=HEAD, now=hub.clock()
        )
    assert count == 2
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        desk.org,
        checkpoints.scene.admin.id,
    )
    with hub.pool.connection() as connection:
        count = release_approvals.valid(
            connection, org=org, wg=wg, repo="dfxswiss/agent", number=127, base="main", head=HEAD, now=hub.clock()
        )
    assert count == 1


def test_a_develop_merge_needs_no_approval(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    pull(checkpoints, 128)
    assert grant(checkpoints, checkpoints.scene.writer.id)[0] == 200
    ident = str(ask(checkpoints, checkpoints.scene.writer, 128)[1]["id"])
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident) == ("merged", None)


def test_the_domain_refuses_without_the_routes_checks(checkpoints: Checkpoints) -> None:
    """`approve` itself refuses a session and a reader, whatever the route let through."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    public = hub.config.public
    values: dict[str, Any] = {
        "repo": REPO,
        "number": 1,
        "base": "main",
        "head_sha": HEAD,
        "credential_id": "AQID",
        "signature": "x",
        "rp_id": public.rp_id,
        "origin": public.origin,
        "now": hub.clock(),
    }
    with hub.pool.connection() as connection, pytest.raises(HubError) as caught:
        release_approvals.approve(
            connection, UUID(checkpoints.scene.admin.id), UUID(str(desk.wg)), session=True, **values
        )
    assert caught.value.code == "mode_needs_instruction"
    with hub.pool.connection() as connection, pytest.raises(HubError) as refused:
        release_approvals.approve(connection, UUID(str(uuid7())), UUID(str(desk.wg)), **values)
    assert refused.value.code in ("forbidden", "not_found")
