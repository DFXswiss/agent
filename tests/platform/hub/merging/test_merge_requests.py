"""U-HUB-merging (ADR-1660 sections 1, 2 and 6): merge grants are deny by default and scoped to person, repository and
base; a merge request pins exactly one merge and is refused when stale, duplicate, spoofed, cross-tenant, frozen or
asked by a session; the freeze stops every merge of an organization.

Red on the old state: no route and no record; a person merged by hand on GitHub with any write permission."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import freeze, grants, requests
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    REPO,
    ask,
    freeze_path,
    grant,
    grants_path,
    hosted_client,
    local_client,
    manage,
    pull,
    requests_path,
    session_client,
    set_pull,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


def test_without_a_grant_nobody_may_request_a_merge(checkpoints: Checkpoints) -> None:
    """Deny by default: not the admin, not a writer - no role, membership or GitHub right grants it."""
    pull(checkpoints, 11)
    for actor in (checkpoints.scene.admin, checkpoints.scene.writer):
        assert ask(checkpoints, actor, 11) == (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_granted_person_requests_one_pinned_merge(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    pull(checkpoints, 12)
    status, made = grant(checkpoints, writer.id)
    assert status == 200, made
    assert (made["repo"], made["base"], made["release"], made["revoked_at"]) == (
        "dfxswiss/agent",
        "develop",
        False,
        None,
    )
    status, body = ask(checkpoints, writer, 12, key="first-key-12")
    assert status == 200, body
    assert (body["repo"], body["number"], body["base"], body["head_sha"]) == ("dfxswiss/agent", 12, "develop", HEAD)
    assert (body["actor_kind"], body["actor_id"], body["origin"], body["grant_id"]) == (
        "user",
        writer.id,
        "api",
        made["id"],
    )
    # pinned to the rules the hub decides with, also before its assessor is in place (`merge_engine.VERSION`)
    assert (body["state"], body["attempts"], body["merge_sha"]) == ("queued", 0, None)
    assert body["policy_version"] == merge_engine.VERSION
    listed = error(checkpoints.scene.reader.browser.get(requests_path(checkpoints)))
    assert listed[0] == 200
    assert [item["id"] for item in listed[1]["requests"]] == [body["id"]]
    assert [row[3]["event"] for row in audit_rows(desk, requests.AUDIT)] == ["queued"]
    assert [row[3] for row in audit_rows(desk, grants.AUDIT_SET)] == [
        {"person_id": writer.id, "release": False, "until": None}
    ]


def test_a_repetition_answers_the_first_request_and_a_changed_one_is_refused(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    pull(checkpoints, 13)
    assert grant(checkpoints, writer.id)[0] == 200
    first = ask(checkpoints, writer, 13, key="replayed-13")
    again = ask(checkpoints, writer, 13, key="replayed-13")
    assert first[0] == again[0] == 200
    assert first[1]["id"] == again[1]["id"]
    changed = ask(checkpoints, writer, 13, key="replayed-13", head_sha="d" * 40)
    assert changed == (409, {"error": "conflict", "detail": {"reason": "idempotency_mismatch"}})
    # a second live request for the same pull request, whoever asks, is a duplicate
    assert grant(checkpoints, checkpoints.scene.admin.id)[0] == 200
    duplicate = ask(checkpoints, checkpoints.scene.admin, 13)
    assert duplicate == (409, {"error": "conflict", "detail": {"reason": "duplicate"}})


def test_a_stale_head_a_moved_base_and_a_closed_pull_request_are_refused(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    pull(checkpoints, 14)
    assert grant(checkpoints, writer.id)[0] == 200
    assert ask(checkpoints, writer, 14, head_sha="e" * 40)[1]["detail"] == {"reason": "stale_head"}
    set_pull(checkpoints, 14, base="feature-x")
    assert ask(checkpoints, writer, 14)[1]["detail"] == {"reason": "base_mismatch"}
    set_pull(checkpoints, 14, base="develop", state="closed")
    assert ask(checkpoints, writer, 14)[1]["detail"] == {"reason": "not_open"}


def test_another_tenants_pull_request_and_an_unlinked_one_are_not_found(checkpoints: Checkpoints) -> None:
    """Cross-tenant: a pull request of the same name in another organization, or one no task of the workgroup is
    linked to, answers `404 not_found` - never a hint that it exists."""
    writer = checkpoints.scene.writer
    assert grant(checkpoints, writer.id)[0] == 200
    pull(checkpoints, 15, org=new_id())  # the same repository name, held by another organization
    assert ask(checkpoints, writer, 15) == (404, {"error": "not_found"})
    assert ask(checkpoints, writer, 16) == (404, {"error": "not_found"})  # unknown to the reader


def test_a_repository_outside_the_organizations_scope_is_refused(checkpoints: Checkpoints) -> None:
    """The organization's scope decides, no list (`test_org_scope.py`): a grant is a person's permission for a name of
    the form `owner/name`; a request for a repository the organization does not keep is not found."""
    writer = checkpoints.scene.writer
    manage(checkpoints)
    # a malformed name is refused by the route's model (`Repo`) before the hub reads anything
    malformed = {"person_id": writer.id, "repo": "not a name", "base": "develop"}
    status, body = error(
        checkpoints.scene.admin.browser.post(grants_path(checkpoints), json=malformed, extensions=NOT_CONTRACT)
    )
    assert (status, body["detail"]) == (400, {"pointers": ["/repo"]}), body
    asked = {"repo": "not a name", "number": 1, "base": "develop", "head_sha": HEAD, "idempotency_key": "key-malformed"}
    status, body = error(writer.browser.post(requests_path(checkpoints), json=asked, extensions=NOT_CONTRACT))
    assert (status, body["detail"]) == (400, {"pointers": ["/repo"]}), body
    assert grant(checkpoints, writer.id, repo="DFXswiss/other")[0] == 200
    status, body = ask(checkpoints, writer, 1, repo="DFXswiss/other")
    assert (status, body["error"]) == (404, "not_found"), body


def test_a_release_base_needs_a_release_grant_of_its_own(checkpoints: Checkpoints) -> None:
    """Explicit release routes: `release` is true exactly for `staging` and `main`; a `develop` grant never covers
    `main`. Into `main` of `dfxswiss/agent` no grant requests a merge at all: only two release approvals order it
    (ADR-1821, `tests/platform/hub/release`)."""
    writer = checkpoints.scene.writer
    pull(checkpoints, 17, base="staging")
    assert grant(checkpoints, writer.id, base="staging")[1]["detail"] == {"pointers": ["/release"]}
    assert grant(checkpoints, writer.id, base="develop", release=True)[1]["detail"] == {"pointers": ["/release"]}
    assert grant(checkpoints, writer.id)[0] == 200
    assert ask(checkpoints, writer, 17, base="staging")[1]["detail"] == {"reason": "no_grant"}
    status, release = grant(checkpoints, writer.id, base="staging", release=True)
    assert (status, release["release"]) == (200, True)
    status, body = ask(checkpoints, writer, 17, base="staging")
    assert (status, body["grant_id"]) == (200, release["id"])
    assert grant(checkpoints, writer.id, base="main", release=True)[0] == 200
    refused = (403, {"error": "forbidden", "detail": {"reason": "release_approval_required"}})
    assert ask(checkpoints, writer, 18, base="main") == refused


def test_a_revoked_or_ended_grant_covers_nothing(checkpoints: Checkpoints) -> None:
    desk, writer = checkpoints.outbox.desk, checkpoints.scene.writer
    pull(checkpoints, 18)
    status, made = grant(checkpoints, writer.id)
    path = f"{grants_path(checkpoints)}/{made['id']}/revoke"
    status, revoked = error(checkpoints.scene.admin.browser.post(path, json={}))
    assert (status, revoked["revoked_by"]) == (200, checkpoints.scene.admin.id)
    assert error(checkpoints.scene.admin.browser.post(path, json={}))[1]["revoked_at"] == revoked["revoked_at"]
    assert ask(checkpoints, writer, 18)[1]["detail"] == {"reason": "no_grant"}
    assert len(audit_rows(desk, grants.AUDIT_REVOKE)) == 1
    assert grant(checkpoints, writer.id, until="2000-01-01T00:00:00.000Z")[1]["detail"] == {"pointers": ["/until"]}


def test_only_a_merge_manager_grants_and_a_session_requests_but_never_grants(checkpoints: Checkpoints) -> None:
    """Since the owner decision of 2026-12-18 a live merge manager sets grants, not every admin
    (`test_merge_managers.py`). Since ADR-1905 an agent acting as a session asks for a merge as its person, under its
    person's grant; it never grants a right or freezes merges, also when its person is a merge manager (no self-grant).
    Red on the old state: the session's request was refused `mode_needs_instruction`."""
    scene_ = checkpoints.scene
    pull(checkpoints, 19)
    body = {"person_id": scene_.writer.id, "repo": REPO, "base": "develop"}
    not_manager = (403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})
    assert error(scene_.writer.browser.post(grants_path(checkpoints), json=body)) == not_manager
    assert error(scene_.admin.browser.post(grants_path(checkpoints), json=body)) == not_manager
    agent = session_client(checkpoints, scene_.admin.id)
    assert error(agent.post(grants_path(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    status, asked = ask(checkpoints, agent, 19)  # before its person's grant: refused like the person
    assert (status, asked) == (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})
    assert grant(checkpoints, scene_.admin.id)[0] == 200
    status, asked = ask(checkpoints, agent, 19)
    assert (status, asked["actor_id"], asked["state"], asked["origin"]) == (200, scene_.admin.id, "queued", "api")
    assert error(agent.put(freeze_path(checkpoints), json={"frozen": True})) == (
        403,
        {"error": "mode_needs_instruction"},
    )


def test_a_local_agent_and_the_hosted_orchestrator_of_one_user_have_the_same_merge_controls(
    checkpoints: Checkpoints,
) -> None:
    """ADR-1750: the same user, rights, resource and input give a local agent and the hosted orchestrator the same
    answer on a merge request, a grant and the freeze - allowed with the user's grant and manager right, refused
    without them, and refused alike to the agents of either kind of another user without `wg:write`. An agent acting
    as a session asks the same way as its user (ADR-1905); the writes that hand out or withdraw authority (a grant, the
    freeze) stay its user's own (`session_agent`)."""
    scene_ = checkpoints.scene
    admin, writer = scene_.admin.id, scene_.writer.id
    for number in (31, 32, 33, 34):
        pull(checkpoints, number)
    local_writer, hosted_writer = local_client(checkpoints, writer), hosted_client(checkpoints, writer)
    local_reader, hosted_reader = (
        local_client(checkpoints, scene_.reader.id),
        hosted_client(checkpoints, scene_.reader.id),
    )
    # without a grant: the same refusal on both sides
    assert ask(checkpoints, local_writer, 31) == ask(checkpoints, hosted_writer, 31)
    assert ask(checkpoints, local_writer, 31)[1]["detail"] == {"reason": "no_grant"}
    assert grant(checkpoints, writer)[0] == 200
    # with the grant: each side's own request is queued as the user's, audited with its agent
    local_status, local_body = ask(checkpoints, local_writer, 32)
    hosted_status, hosted_body = ask(checkpoints, hosted_writer, 33)
    assert (local_status, hosted_status) == (200, 200), (local_body, hosted_body)
    assert (local_body["actor_id"], hosted_body["actor_id"]) == (writer, writer)
    assert local_body["state"] == hosted_body["state"] == "queued"
    # another user's agents of both kinds: the same refusal (the reader has no `wg:write` and no grant)
    assert ask(checkpoints, local_reader, 34)[0] == ask(checkpoints, hosted_reader, 34)[0] == 403
    # the freeze and the grants: a merge manager's agents of both kinds alike, nobody else's
    local_admin, hosted_admin = local_client(checkpoints, admin), hosted_client(checkpoints, admin)
    for client in (local_admin, hosted_admin):
        for frozen in (True, False):
            status, body = error(client.put(freeze_path(checkpoints), json={"frozen": frozen}))
            assert status == 200, body
    body = {"person_id": scene_.reader.id, "repo": REPO, "base": "develop"}
    assert error(local_writer.post(grants_path(checkpoints), json=body)) == error(
        hosted_writer.post(grants_path(checkpoints), json=body)
    )
    assert error(hosted_writer.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 403
    # an orchestrator made from a session stays a session, and a session asks as its user (ADR-1905)
    status, asked = ask(checkpoints, session_client(checkpoints, writer), 34)
    assert (status, asked["actor_id"], asked["state"]) == (200, writer, "queued")


def test_a_reader_cannot_request_and_only_the_requester_or_an_admin_cancels(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    pull(checkpoints, 20)
    assert grant(checkpoints, scene_.reader.id)[0] == 200
    assert ask(checkpoints, scene_.reader, 20)[0] == 403  # a grant never replaces `wg:write`
    assert grant(checkpoints, scene_.admin.id)[0] == 200
    status, made = ask(checkpoints, scene_.admin, 20)
    assert status == 200, made
    path = f"{requests_path(checkpoints)}/{made['id']}/cancel"
    assert error(scene_.writer.browser.post(path, json={})) == (403, {"error": "forbidden"})
    status, cancelled = error(scene_.admin.browser.post(path, json={}))
    assert (status, cancelled["state"], cancelled["reason"]) == (200, "cancelled", "cancelled")
    assert error(scene_.admin.browser.post(path, json={}))[1]["state"] == "cancelled"


def test_the_freeze_stops_new_requests_and_is_audited(checkpoints: Checkpoints) -> None:
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    pull(checkpoints, 21)
    assert grant(checkpoints, scene_.writer.id)[0] == 200
    shown = error(scene_.reader.browser.get(freeze_path(checkpoints)))
    assert shown == (200, {"frozen": False, "set_by": None, "set_at": None, "can_manage": False})
    assert error(scene_.writer.browser.put(freeze_path(checkpoints), json={"frozen": True})) == (
        403,
        {"error": "forbidden", "detail": {"reason": "not_merge_manager"}},
    )
    status, frozen = error(scene_.admin.browser.put(freeze_path(checkpoints), json={"frozen": True}))
    assert (status, frozen["frozen"], frozen["set_by"]) == (200, True, scene_.admin.id)
    unknown = {"frozen": True, "reason": "x"}  # the freeze holds no text: an unknown field is refused
    assert error(scene_.admin.browser.put(freeze_path(checkpoints), json=unknown, extensions=NOT_CONTRACT))[0] == 400
    assert ask(checkpoints, scene_.writer, 21) == (409, {"error": "conflict", "detail": {"reason": "frozen"}})
    assert error(scene_.admin.browser.put(freeze_path(checkpoints), json={"frozen": False}))[1]["frozen"] is False
    assert ask(checkpoints, scene_.writer, 21)[0] == 200
    assert [row[3] for row in audit_rows(desk, freeze.AUDIT)] == [{"frozen": True}, {"frozen": False}]


def test_a_grant_needs_an_active_member_room_and_a_live_workgroup(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    assert grant(checkpoints, new_id())[1]["detail"] == {"pointers": ["/person_id"]}
    body = {"person_id": scene_.writer.id, "repo": REPO, "base": "develop"}
    assert error(scene_.admin.browser.post(f"/v1/workgroups/{new_id()}/merge-grants", json=body))[0] == 404
    monkeypatch.setattr(grants, "MAX_OPEN", 1)
    assert grant(checkpoints, scene_.writer.id)[0] == 200
    assert grant(checkpoints, scene_.admin.id)[1]["detail"] == {"pointers": [""]}
    desk.execute("UPDATE hub.wg SET is_default = false, archived_seq = created_seq + 1 WHERE id = %s", desk.wg)
    assert grant(checkpoints, scene_.reader.id) == (403, {"error": "forbidden"})


def test_the_lists_answer_open_grants_and_live_requests_and_say_when_they_cut(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_, clock = checkpoints.scene, checkpoints.outbox.hub.clock
    reader, admin = scene_.reader.browser, scene_.admin.browser
    status, first = grant(checkpoints, scene_.writer.id)
    assert status == 200
    again = grant(checkpoints, scene_.writer.id)  # the same open grant again changes nothing
    assert (again[0], again[1]["id"]) == (200, first["id"])
    clock.advance(1)
    other = grant(checkpoints, scene_.admin.id)[1]
    for ident in (first["id"], other["id"]):
        assert error(admin.post(f"{grants_path(checkpoints)}/{ident}/revoke", json={}))[0] == 200
    clock.advance(1)
    kept = grant(checkpoints, scene_.writer.id)[1]
    status, listed = error(reader.get(grants_path(checkpoints)))
    assert (status, listed["cut"]) == (200, False)
    assert [item["id"] for item in listed["grants"]] == [kept["id"], other["id"], first["id"]]
    assert listed["grants"][0] == kept
    monkeypatch.setattr(grants, "ENDED_SHOWN", 1)
    cut = error(reader.get(grants_path(checkpoints)))[1]
    assert ([item["id"] for item in cut["grants"]], cut["cut"]) == ([kept["id"], other["id"]], True)
    assert error(admin.post(f"{grants_path(checkpoints)}/{new_id()}/revoke", json={})) == (404, {"error": "not_found"})
    for number in (22, 23):
        clock.advance(1)
        pull(checkpoints, number)
        assert ask(checkpoints, scene_.writer, number)[0] == 200
    monkeypatch.setattr(requests, "LIVE_SHOWN", 1)
    shown = error(reader.get(requests_path(checkpoints)))[1]
    assert ([item["number"] for item in shown["requests"]], shown["cut"]) == ([23], True)


def test_a_session_cancels_as_its_person_and_an_unknown_request_is_not_found(checkpoints: Checkpoints) -> None:
    """ADR-1905: the agent of the requesting person, also one acting as a session, cancels as that person; another
    person's agent is refused as that person would be."""
    scene_ = checkpoints.scene
    pull(checkpoints, 24)
    assert grant(checkpoints, scene_.admin.id)[0] == 200
    status, made = ask(checkpoints, scene_.admin, 24)
    assert status == 200
    path = f"{requests_path(checkpoints)}/{made['id']}/cancel"
    assert error(local_client(checkpoints, scene_.writer.id).post(path, json={})) == (403, {"error": "forbidden"})
    status, cancelled = error(session_client(checkpoints, scene_.admin.id).post(path, json={}))
    assert (status, cancelled["state"], cancelled["reason"]) == (200, "cancelled", "cancelled")
    unknown = f"{requests_path(checkpoints)}/{new_id()}/cancel"
    assert error(scene_.admin.browser.post(unknown, json={})) == (404, {"error": "not_found"})


def _beside_a_change(checkpoints: Checkpoints, change: str, params: tuple[Any, ...], call: Callable[[], Any]) -> Any:
    """The answer of `call`, a request started while another transaction holds the row it changed by `change`: the
    request reads the row as it was, waits for its lock and is answered once that transaction committed."""
    hub, answers = checkpoints.outbox.hub, []
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute(change, params)
        racing = threading.Thread(target=lambda: answers.append(call()))
        racing.start()
        deadline = time.monotonic() + 10
        # a backend the holder blocks: this request alone (the server's other databases have lock waits of their own)
        blocked = "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid))"
        with hub.pool.connection() as probe:
            probe.autocommit = True
            while probe.execute(blocked, (holder.info.backend_pid,)).fetchone() == (0,):
                assert racing.is_alive()  # the request waits for the row, it does not end before
                assert time.monotonic() < deadline
                time.sleep(0.001)
    racing.join()
    [answer] = answers
    return answer


def _while_held(checkpoints: Checkpoints, hold: str, params: tuple[Any, ...], call: Callable[[], Any]) -> Any:
    """The answer of `call`, a repetition that changes nothing, made while another transaction holds its row by `hold`
    (`FOR UPDATE`): it must answer without waiting for that lock - before, its own `FOR UPDATE` waited for it."""
    hub, answers = checkpoints.outbox.hub, []
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute(hold, params)
        repeating = threading.Thread(target=lambda: answers.append(call()))
        repeating.start()
        repeating.join(10)
        waited = repeating.is_alive()  # still running: it waits for the holder's lock
    repeating.join()
    assert not waited, "the repetition waited for the row lock"
    [answer] = answers
    return answer


def test_a_repetition_takes_no_row_lock(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4 (develop 82805c81): the cancel of an ended request, the revoke of a revoked grant and a freeze
    with the state it has took their row `FOR UPDATE` before they found nothing to change - a write transaction with a
    durable commit of a row lock alone. They are answered from a read: one answers while another transaction holds the
    row, and writes no audit row of its own."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    admin = scene_.admin.browser
    pull(checkpoints, 26)
    assert grant(checkpoints, scene_.admin.id)[0] == 200
    status, made = ask(checkpoints, scene_.admin, 26)
    assert status == 200, made
    cancel = f"{requests_path(checkpoints)}/{made['id']}/cancel"
    assert error(admin.post(cancel, json={}))[1]["state"] == "cancelled"
    status, other = grant(checkpoints, scene_.writer.id)
    assert status == 200, other
    revoke = f"{grants_path(checkpoints)}/{other['id']}/revoke"
    assert error(admin.post(revoke, json={}))[0] == 200
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    [(audits,)] = desk.rows("SELECT count(*) FROM hub.audit")
    status, cancelled = _while_held(
        checkpoints,
        "SELECT 1 FROM hub.merge_request WHERE id = %s FOR UPDATE",
        (made["id"],),
        lambda: error(admin.post(cancel, json={})),
    )
    assert (status, cancelled["state"]) == (200, "cancelled")
    status, revoked = _while_held(
        checkpoints,
        "SELECT 1 FROM hub.merge_grant WHERE id = %s FOR UPDATE",
        (other["id"],),
        lambda: error(admin.post(revoke, json={})),
    )
    assert (status, revoked["revoked_by"]) == (200, scene_.admin.id)
    status, frozen = _while_held(
        checkpoints,
        "SELECT 1 FROM hub.merge_freeze WHERE org_id = %s FOR UPDATE",
        (scene_.org,),
        lambda: error(admin.put(freeze_path(checkpoints), json={"frozen": True})),
    )
    assert (status, frozen["frozen"]) == (200, True)
    # the guard's rows of unchanged repeats (`agent_hub.http.writelog`, windowed) alone, none of the merge audits
    added = desk.rows("SELECT action FROM hub.audit ORDER BY seq OFFSET %s", audits)
    assert {row[0] for row in added} <= {"request.write"}, added


def test_a_change_between_the_read_and_the_lock_is_kept(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4: a cancel, a revoke and a freeze read their row without a lock and answer a repetition from
    that read; only a change is locked and read again. A row another transaction changed between the two reads is
    waited for and kept as it is: the request answers it unchanged and audits nothing of its own."""
    desk, scene_, clock = checkpoints.outbox.desk, checkpoints.scene, checkpoints.outbox.hub.clock
    admin = scene_.admin.browser
    pull(checkpoints, 25)
    assert grant(checkpoints, scene_.admin.id)[0] == 200
    status, made = ask(checkpoints, scene_.admin, 25)
    assert status == 200, made
    now = clock()
    status, cancelled = _beside_a_change(
        checkpoints,
        "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', updated_at = %s, ended_at = %s"
        " WHERE id = %s",
        (now, now, made["id"]),
        lambda: error(admin.post(f"{requests_path(checkpoints)}/{made['id']}/cancel", json={})),
    )
    assert (status, cancelled["state"], cancelled["reason"]) == (200, "cancelled", "cancelled")
    assert [row[3]["event"] for row in audit_rows(desk, requests.AUDIT) if row[3]["event"] == "cancel"] == []
    status, other = grant(checkpoints, scene_.writer.id)
    assert status == 200, other
    status, revoked = _beside_a_change(
        checkpoints,
        "UPDATE hub.merge_grant SET revoked_by = %s, revoked_at = %s WHERE id = %s",
        (scene_.writer.id, now, other["id"]),
        lambda: error(admin.post(f"{grants_path(checkpoints)}/{other['id']}/revoke", json={})),
    )
    assert (status, revoked["revoked_by"]) == (200, scene_.writer.id)  # the other transaction's revoke, kept
    assert audit_rows(desk, grants.AUDIT_REVOKE) == []
    for frozen_ in (True, False):  # the organization's row exists, not frozen
        assert error(admin.put(freeze_path(checkpoints), json={"frozen": frozen_}))[0] == 200
    status, frozen = _beside_a_change(
        checkpoints,
        "UPDATE hub.merge_freeze SET frozen = true, set_by = %s, set_at = %s WHERE org_id = %s",
        (scene_.writer.id, now, scene_.org),
        lambda: error(admin.put(freeze_path(checkpoints), json={"frozen": True})),
    )
    assert (status, frozen["frozen"], frozen["set_by"]) == (200, True, scene_.writer.id)
    assert [row[3] for row in audit_rows(desk, freeze.AUDIT)] == [{"frozen": True}, {"frozen": False}]


def test_two_first_freezes_write_once_and_audit_once(checkpoints: Checkpoints) -> None:
    """Review 2 of #1729: for an organization without a row in `hub.merge_freeze`, `FOR UPDATE` locks nothing, so two
    first freezes at the same time both wrote - the later one overwrote `set_by` and `set_at` and added a second audit
    row. Here the first freeze runs in another transaction (`freeze.put`, its row and its audit row uncommitted) while
    the request reads no row, finds none to lock and waits for that row (a wait on the other transaction, not on the
    audit lock); once it is committed, the request answers it unchanged, so one write and one audit row stay."""
    desk, scene_ = checkpoints.outbox.desk, checkpoints.scene
    hub, clock = checkpoints.outbox.hub, checkpoints.outbox.hub.clock
    manage(checkpoints)
    assert desk.rows("SELECT count(*) FROM hub.merge_freeze") == [(0,)]
    first = clock()
    clock.advance(1)
    answers: list[Any] = []
    waits: list[Any] = []
    with hub.pool.connection() as holder, holder.transaction():
        freeze.put(holder, UUID(scene_.admin.id), UUID(scene_.org), frozen_=True, now=first)
        racing = threading.Thread(
            target=lambda: answers.append(
                error(scene_.admin.browser.put(freeze_path(checkpoints), json={"frozen": True}))
            )
        )
        racing.start()
        deadline = time.monotonic() + 10
        blocked = "SELECT wait_event FROM pg_catalog.pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid))"
        with hub.pool.connection() as probe:
            probe.autocommit = True
            while not (waits := probe.execute(blocked, (holder.info.backend_pid,)).fetchall()):
                assert racing.is_alive()  # the request waits for the first freeze's row, it does not end before
                assert time.monotonic() < deadline
                time.sleep(0.001)
    racing.join()
    assert waits == [("transactionid",)]  # the row of the other transaction, not the audit lock (`advisory`)
    [(status, frozen)] = answers
    assert (status, frozen["frozen"], frozen["set_at"]) == (200, True, format_time(first))
    assert desk.rows("SELECT count(*) FROM hub.merge_freeze") == [(1,)]
    assert [row[3] for row in audit_rows(desk, freeze.AUDIT)] == [{"frozen": True}]


def test_thawing_an_organization_that_was_never_frozen_changes_nothing(checkpoints: Checkpoints) -> None:
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin.browser
    manage(checkpoints)
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": False})) == (
        200,
        {"frozen": False, "set_by": None, "set_at": None},
    )
    assert desk.rows("SELECT count(*) FROM hub.merge_freeze") == [(0,)]
    assert audit_rows(desk, freeze.AUDIT) == []


@switched_off
def test_switched_off_no_route_exists(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    assert error(scene_.admin.browser.get(grants_path(checkpoints)))[0] == 404
    assert error(scene_.admin.browser.get(requests_path(checkpoints)))[0] == 404
    assert error(scene_.admin.browser.get(freeze_path(checkpoints)))[0] == 404
