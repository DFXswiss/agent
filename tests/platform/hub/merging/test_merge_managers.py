"""U-HUB-merging (ADR-1660, owner decisions of 2026-12-18 and 2026-12-29): who sets merge grants and freezes merges.

An admin appoints and ends merge managers, never a session; an active admin, or a live merge manager who is an active
member, sets and revokes grants and freezes and thaws - a member who is neither is refused `403 forbidden` with the
reason `not_merge_manager`; an ended manager loses the right at once and the grants the manager set stay; `can_manage`
tells a client whom the hub allows; the org audit filters by its target.

Every admin of an organization has the same means (amendment of 2026-12-29): by the role alone, without an appointment,
an active admin manages and asks the hub to merge into a base that is no release branch without a grant, in every
workgroup that is not archived and without write access of their own; the executor asks the same again right before
the write. A release branch - `staging`, `main` or a name of the organization's own
list - still needs a grant, a member still needs one everywhere, and so does the session of an admin. Red on the old
state: of two admins only the one with a row of `hub.merge_manager` could set a grant (`not_merge_manager` for the
other), and an admin without a grant was refused `no_grant`."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import query
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, managers, policy
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.merging.support import (
    HEAD,
    REPO,
    Engine,
    Writer,
    ask,
    freeze_path,
    grant,
    grants_path,
    hosted_client,
    local_client,
    manage,
    managers_path,
    pull,
    requests_path,
    session_client,
)
from tests.platform.hub.merging.test_executor import run, state
from tests.platform.hub.merging.test_session_merge import finished, merge
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

NOT_MANAGER = (403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})
NO_GRANT = (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})


def grant_body(person: str, base: str = "develop") -> dict[str, str]:
    return {"person_id": person, "repo": REPO, "base": base}


def test_an_admin_whose_appointment_ended_keeps_the_right_by_the_role(checkpoints: Checkpoints) -> None:
    """The owner's rows of 2026-12-21 and 2026-12-22: an admin's appointment ended, and the admin was refused what
    another admin could do. Red on the old state (`not_merge_manager`)."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    admin = scene_.admin.browser
    ended = error(admin.post(f"{managers_path(checkpoints)}/{manage(checkpoints)['id']}/end", json={}))
    assert ended[0] == 200, ended
    status, made = error(admin.post(grants_path(checkpoints), json=grant_body(scene_.writer.id)))
    assert (status, made["set_by"]) == (200, scene_.admin.id)
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    assert error(admin.post(f"{grants_path(checkpoints)}/{made['id']}/revoke", json={}))[0] == 200
    assert desk.rows("SELECT count(*) FROM hub.merge_manager WHERE ended_at IS NULL") == [(0,)]


def test_a_member_appointed_manager_sets_grants_and_freezes_and_the_admin_appoints_once(
    checkpoints: Checkpoints,
) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    writer = scene_.writer.browser
    assert error(writer.post(grants_path(checkpoints), json=grant_body(scene_.writer.id))) == NOT_MANAGER
    first = manage(checkpoints, scene_.writer.id)
    assert (first["person_id"], first["set_by"], first["ended_by"], first["ended_at"]) == (
        scene_.writer.id,
        scene_.admin.id,
        None,
        None,
    )
    assert manage(checkpoints, scene_.writer.id) == first  # the same live manager again changes nothing
    status, made = error(writer.post(grants_path(checkpoints), json=grant_body(scene_.reader.id)))
    assert (status, made["set_by"]) == (200, scene_.writer.id)
    status, frozen = error(writer.put(freeze_path(checkpoints), json={"frozen": True}))
    assert (status, frozen["set_by"]) == (200, scene_.writer.id)
    assert error(writer.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    status, revoked = error(writer.post(f"{grants_path(checkpoints)}/{made['id']}/revoke", json={}))
    assert (status, revoked["revoked_by"]) == (200, scene_.writer.id)
    assert [row[1:] for row in audit_rows(desk, managers.AUDIT_SET)] == [
        (UUID(scene_.admin.id), first["id"], {"person_id": scene_.writer.id})
    ]


def test_only_an_admin_appoints_and_ends_and_never_a_session(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    body = {"person_id": scene_.writer.id}
    assert error(scene_.writer.browser.post(managers_path(checkpoints), json=body)) == (403, {"error": "forbidden"})
    agent = session_client(checkpoints, scene_.admin.id)
    assert error(agent.post(managers_path(checkpoints), json=body)) == (403, {"error": "mode_needs_instruction"})
    made = manage(checkpoints, scene_.writer.id)
    end = f"{managers_path(checkpoints)}/{made['id']}/end"
    assert error(scene_.writer.browser.post(end, json={})) == (403, {"error": "forbidden"})
    assert error(agent.post(end, json={})) == (403, {"error": "mode_needs_instruction"})
    # a session of a live manager stays refused on grants and the freeze as well
    manage(checkpoints)
    assert error(agent.post(grants_path(checkpoints), json=grant_body(scene_.writer.id))) == (
        403,
        {"error": "mode_needs_instruction"},
    )
    assert error(agent.put(freeze_path(checkpoints), json={"frozen": True})) == (
        403,
        {"error": "mode_needs_instruction"},
    )
    outside = f"/v1/orgs/{new_id()}/merge-managers"
    assert error(scene_.admin.browser.post(outside, json=body)) == (404, {"error": "not_found"})


def test_the_person_must_be_an_active_member(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    scene_ = checkpoints.scene
    path = managers_path(checkpoints)
    refused = error(scene_.admin.browser.post(path, json={"person_id": new_id()}))
    assert refused == (400, {"error": "request_invalid", "detail": {"pointers": ["/person_id"]}})
    unknown = {"person_id": scene_.writer.id, "role": "admin"}
    assert error(scene_.admin.browser.post(path, json=unknown, extensions=NOT_CONTRACT))[0] == 400
    monkeypatch.setattr(managers, "MAX_LIVE", 1)
    manage(checkpoints)
    full = error(scene_.admin.browser.post(path, json={"person_id": scene_.writer.id}))
    assert full == (400, {"error": "request_invalid", "detail": {"pointers": [""]}})


def test_an_ended_manager_loses_the_right_at_once_and_the_grants_stay(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    made = manage(checkpoints, scene_.writer.id)
    writer = scene_.writer.browser
    status, granted = error(writer.post(grants_path(checkpoints), json=grant_body(scene_.writer.id)))
    assert status == 200, granted
    end = f"{managers_path(checkpoints)}/{made['id']}/end"
    status, ended = error(scene_.admin.browser.post(end, json={}))
    assert (status, ended["ended_by"], ended["id"]) == (200, scene_.admin.id, made["id"])
    assert ended["ended_at"] is not None
    again = error(scene_.admin.browser.post(end, json={}))  # an ended manager stays ended, unchanged
    assert again == (200, ended)
    assert error(writer.post(f"{grants_path(checkpoints)}/{granted['id']}/revoke", json={})) == NOT_MANAGER
    assert error(writer.put(freeze_path(checkpoints), json={"frozen": True})) == NOT_MANAGER
    # the grant the ended manager set stays valid: its person still requests a merge
    pull(checkpoints, 31)
    assert ask(checkpoints, scene_.writer, 31)[0] == 200
    assert [row[3] for row in audit_rows(desk, managers.AUDIT_END)] == [{"person_id": scene_.writer.id}]
    unknown = f"{managers_path(checkpoints)}/{new_id()}/end"
    assert error(scene_.admin.browser.post(unknown, json={})) == (404, {"error": "not_found"})
    # appointed again: a new live row beside the ended one
    back = manage(checkpoints, scene_.writer.id)
    assert back["id"] != made["id"]
    assert error(writer.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200


def test_a_manager_who_left_the_organization_loses_the_right(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    manage(checkpoints, scene_.writer.id)
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        desk.org,
        scene_.writer.id,
    )
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert managers.is_manager(connection, UUID(str(desk.org)), UUID(scene_.writer.id)) is False


def test_can_manage_says_whom_the_hub_allows(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    for actor in (scene_.admin, scene_.writer, scene_.reader):
        allowed = actor is scene_.admin  # by the role, without a row
        assert error(actor.browser.get(grants_path(checkpoints)))[1]["can_manage"] is allowed
        assert error(actor.browser.get(freeze_path(checkpoints)))[1]["can_manage"] is allowed
        assert error(actor.browser.get(managers_path(checkpoints)))[1]["can_manage"] is allowed
    made = manage(checkpoints, scene_.reader.id)
    reader, admin = scene_.reader.browser, scene_.admin.browser
    assert error(reader.get(grants_path(checkpoints)))[1]["can_manage"] is True
    assert error(reader.get(freeze_path(checkpoints)))[1] == {
        "frozen": False,
        "set_by": None,
        "set_at": None,
        "can_manage": True,
    }
    status, listed = error(reader.get(managers_path(checkpoints)))
    assert (status, listed) == (200, {"managers": [made], "cut": False, "can_manage": True})
    assert error(admin.post(f"{managers_path(checkpoints)}/{made['id']}/end", json={}))[0] == 200
    assert error(reader.get(grants_path(checkpoints)))[1]["can_manage"] is False
    assert error(scene_.admin.browser.get(f"/v1/orgs/{new_id()}/merge-managers"))[0] == 404


def test_the_list_answers_live_managers_and_says_when_it_cuts(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene_, clock = checkpoints.scene, checkpoints.outbox.hub.clock
    admin = scene_.admin.browser
    first = manage(checkpoints, scene_.writer.id)
    clock.advance(1)
    assert error(admin.post(f"{managers_path(checkpoints)}/{first['id']}/end", json={}))[0] == 200
    clock.advance(1)
    second = manage(checkpoints, scene_.reader.id)
    assert error(admin.post(f"{managers_path(checkpoints)}/{second['id']}/end", json={}))[0] == 200
    clock.advance(1)
    live = manage(checkpoints)
    listed = error(scene_.writer.browser.get(managers_path(checkpoints)))[1]
    assert ([item["id"] for item in listed["managers"]], listed["cut"]) == (
        [live["id"], second["id"], first["id"]],
        False,
    )
    monkeypatch.setattr(managers, "ENDED_SHOWN", 1)
    cut = error(scene_.writer.browser.get(managers_path(checkpoints)))[1]
    assert ([item["id"] for item in cut["managers"]], cut["cut"]) == ([live["id"], second["id"]], True)


def test_the_audit_filters_by_its_target(checkpoints: Checkpoints) -> None:
    """`GET /v1/orgs/{org}/audit?target=`: only the rows of that target, combined with `action` and `wg`."""
    scene_ = checkpoints.scene
    admin = scene_.admin.browser
    one = grant(checkpoints, scene_.writer.id)[1]
    other = grant(checkpoints, scene_.reader.id)[1]
    assert error(admin.post(f"{grants_path(checkpoints)}/{one['id']}/revoke", json={}))[0] == 200
    path = f"/v1/orgs/{scene_.org}/audit"

    def listed(**query: str) -> list[tuple[str, str]]:
        status, body = error(admin.get(path, params={"limit": "200", **query}))
        assert status == 200, body
        return [(row["action"], row["target_id"]) for row in body["rows"]]

    assert listed(target=one["id"]) == [
        ("workgroup.merge_grant_revoke", one["id"]),
        ("workgroup.merge_grant", one["id"]),
    ]
    assert listed(target=other["id"]) == [("workgroup.merge_grant", other["id"])]
    assert listed(target=one["id"], action="workgroup.merge_grant_revoke") == [
        ("workgroup.merge_grant_revoke", one["id"])
    ]
    assert listed(target=one["id"], action="workgroup") == listed(target=one["id"])
    assert listed(target=one["id"], wg=str(scene_.wg)) == listed(target=one["id"])
    assert listed(target=one["id"], wg=new_id()) == []
    assert listed(target="no such target") == []
    too_long = error(admin.get(path, params={"target": "x" * 129}, extensions=NOT_CONTRACT))
    assert too_long == (400, {"error": "request_invalid", "detail": {"pointers": ["/target"]}})
    control = error(admin.get(path, params={"target": "a\tb"}, extensions=NOT_CONTRACT))
    assert control == (400, {"error": "request_invalid", "detail": {"pointers": ["/target"]}})
    # a cursor beyond a bigint is refused before any statement (Review 2 of #1709)
    beyond = {"target": one["id"], "before": b64u_encode(f'{{"seq":{2**63}}}'.encode())}
    refused = error(admin.get(path, params=beyond, extensions=NOT_CONTRACT))
    assert refused == (400, {"error": "request_invalid", "detail": {"pointers": ["/before"]}})


def test_the_target_filter_reads_a_bounded_window_and_pages_on(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1687 (ADR-1191): a list of one action of a target reads at most `TARGET_SCAN` rows of it; a page
    that the window did not fill says where to go on (`next_before`), so every filter combination finds every row, and
    `next_before` null is still the end. Every other list goes down the ranges of the target and has no such window."""
    scene_ = checkpoints.scene
    admin = scene_.admin.browser
    one = grant(checkpoints, scene_.writer.id)[1]
    assert error(admin.post(f"{grants_path(checkpoints)}/{one['id']}/revoke", json={}))[0] == 200
    path = f"/v1/orgs/{scene_.org}/audit"
    monkeypatch.setattr(query, "TARGET_SCAN", 1)

    def pages(**filters: str) -> list[list[str]]:
        """Every page of the list in order, each as its rows' actions."""
        found, before = [], None
        while True:
            params = {"target": one["id"], "limit": "200", **filters, **({} if before is None else {"before": before})}
            status, body = error(admin.get(path, params=params))
            assert status == 200, body
            found.append([row["action"] for row in body["rows"]])
            before = body["next_before"]
            if before is None:
                return found

    revoke, made = "workgroup.merge_grant_revoke", "workgroup.merge_grant"
    assert pages() == [[revoke, made]]  # no window: the ranges of the target
    assert pages(action="workgroup") == [[revoke, made]]
    assert pages(action=made) == [[made], []]  # a leaf action takes only its own rows into the window
    assert pages(action=made, wg=new_id()) == [[], []]  # nothing matches, and the list still ends
    assert pages(wg=new_id()) == [[]]
    # a full window that matches more rows than `limit`: the cursor is the page's last row, not the window's oldest one,
    # so the second page reads the rest of the window, which no longer fills, and ends the list
    monkeypatch.setattr(query, "TARGET_SCAN", 2)
    assert pages(limit="1") == [[revoke], [made]]
    assert pages(action="workgroup", limit="1") == [[revoke], [made]]  # the same for a page a group filters
    monkeypatch.setattr(query, "TARGET_SCAN", 250)
    assert pages() == [[revoke, made]]
    # a page that fills before its window ends goes on after its own last row, and the short page after it ends (#1755)
    assert pages(limit="1") == [[revoke], [made]]
    assert pages(action=made, wg=str(scene_.wg)) == [[made]]


def test_a_leaf_action_names_no_dotted_group() -> None:
    assert query._leaf("workgroup.merge_grant")  # `workgroup.merge_grant_revoke` is no dotted child
    assert not query._leaf("workgroup")  # a group, no action
    assert not query._leaf("read.org.costs")  # `read.org.costs.person` lies below it
    assert not query._leaf("no.such.action")


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def role(checkpoints: Checkpoints, person: str, name: str) -> None:
    """The person's role in the scene's organization (`admin` or `member`)."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.org_member SET role = %s WHERE org_id = %s AND principal_id = %s", name, desk.org, person)


def test_two_admins_have_the_same_means_without_an_appointment(checkpoints: Checkpoints) -> None:
    """The owner's rule: nothing one admin can do is refused to another. No row of `hub.merge_manager` exists."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    role(checkpoints, scene_.writer.id, "admin")
    for number, admin in enumerate((scene_.admin, scene_.writer), start=1):
        client = admin.browser
        for path in (grants_path(checkpoints), freeze_path(checkpoints), managers_path(checkpoints)):
            assert error(client.get(path))[1]["can_manage"] is True
        body = {"person_id": scene_.reader.id, "repo": REPO, "base": f"feature-{number}"}
        status, made = error(client.post(grants_path(checkpoints), json=body))
        assert (status, made["set_by"]) == (200, admin.id)
        status, revoked = error(client.post(f"{grants_path(checkpoints)}/{made['id']}/revoke", json={}))
        assert (status, revoked["revoked_by"]) == (200, admin.id)
        for frozen in (True, False):
            status, shown = error(client.put(freeze_path(checkpoints), json={"frozen": frozen}))
            assert (status, shown["frozen"], shown["set_by"]) == (200, frozen, admin.id)
        release = {"person_id": admin.id, "repo": REPO, "base": "main", "release": True}
        assert error(client.post(grants_path(checkpoints), json=release))[0] == 200
        pull(checkpoints, 80 + number)
        status, asked = ask(checkpoints, admin, 80 + number)
        assert (status, asked["grant_id"], asked["actor_id"]) == (200, None, admin.id)
    assert desk.rows("SELECT count(*) FROM hub.merge_manager") == [(0,)]


def test_an_admin_merges_without_a_grant_through_the_executor(checkpoints: Checkpoints) -> None:
    admin = checkpoints.scene.admin
    pull(checkpoints, 83)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    status, made = ask(checkpoints, admin, 83)
    assert (status, made["state"], made["grant_id"], made["origin"]) == (200, "queued", None, "api")
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, made["id"])[:2] == ("merged", None)
    assert writer.calls == [(made["id"], HEAD, "squash")]


def test_the_checks_of_the_head_and_the_freeze_hold_an_admin_too(checkpoints: Checkpoints) -> None:
    """The role replaces the grant alone: a failed assessment refuses, a moved head and the freeze are a conflict."""
    admin = checkpoints.scene.admin
    pull(checkpoints, 84)
    assert ask(checkpoints, admin, 84, head_sha="e" * 40)[1]["detail"] == {"reason": "stale_head"}
    assert error(admin.browser.put(freeze_path(checkpoints), json={"frozen": True}))[0] == 200
    assert ask(checkpoints, admin, 84)[1]["detail"] == {"reason": "frozen"}
    assert error(admin.browser.put(freeze_path(checkpoints), json={"frozen": False}))[0] == 200
    engine, writer = Engine(refuse=("review2_missing",)), Writer()
    policy.configure(assessor=engine)
    made = ask(checkpoints, admin, 84)[1]
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == ("refused", "assessment_failed")
    assert writer.calls == []


@pytest.mark.parametrize("base", ["staging", "master", "Master", "trunk"])
def test_a_release_branch_needs_a_grant_of_an_admin_too(checkpoints: Checkpoints, base: str) -> None:
    """`staging` by the hub's own rule, the others by the organization's list, in any case."""
    desk = checkpoints.outbox.desk
    names = ["master", "trunk"]
    desk.execute("UPDATE hub.org_release_branches SET branches = %s WHERE org_id = %s", names, desk.org)
    pull(checkpoints, 85, base=base)
    assert ask(checkpoints, checkpoints.scene.admin, 85, base=base) == NO_GRANT
    release = {"release": True} if base == "staging" else {}
    status, made = grant(checkpoints, checkpoints.scene.admin.id, base=base, **release)
    assert status == 200, made
    status, asked = ask(checkpoints, checkpoints.scene.admin, 85, base=base)
    assert (status, asked["grant_id"]) == (200, made["id"])


def test_without_the_list_of_release_branches_an_admin_needs_a_grant(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """Fail closed (`releasebranches.held`): without the row every branch counts as a release branch."""
    owner.execute("DELETE FROM hub.org_release_branches WHERE org_id = %s", (checkpoints.outbox.desk.org,))
    pull(checkpoints, 86)
    assert ask(checkpoints, checkpoints.scene.admin, 86) == NO_GRANT


def access(checkpoints: Checkpoints, person: str, level: str | None) -> None:
    """The person's own access to the scene's workgroup: `read`, `write` or none."""
    desk = checkpoints.outbox.desk
    if level is None:
        change = "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %s AND user_id = %s"
        desk.execute(change, desk.wg, person)
        return
    desk.execute("UPDATE hub.wg_access SET access = %s WHERE wg_id = %s AND user_id = %s", level, desk.wg, person)


def archive(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.wg SET is_default = false, archived_seq = created_seq + 1 WHERE id = %s", desk.wg)


def lose(checkpoints: Checkpoints, person: str, lost: str) -> None:
    """End what the merge request of the admin `person` stands on."""
    desk = checkpoints.outbox.desk
    if lost == "role":
        role(checkpoints, person, "member")
    elif lost == "membership":
        change = "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s"
        desk.execute(change, desk.org, person)
    elif lost == "workgroup":
        archive(checkpoints)
    else:
        desk.execute("UPDATE hub.org_release_branches SET branches = %s WHERE org_id = %s", ["develop"], desk.org)


LOST = pytest.mark.parametrize("lost", ["role", "membership", "workgroup", "branch"])


@LOST
@pytest.mark.parametrize("level", ["write", None])
def test_an_admin_whose_right_ended_while_queued_merges_nothing(
    checkpoints: Checkpoints, lost: str, level: str | None
) -> None:
    """The executor asks again right before the write: the role or the membership is gone, the workgroup was archived,
    or the base became a release branch, whether or not the admin has write access of their own."""
    admin = checkpoints.scene.admin
    pull(checkpoints, 87)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    access(checkpoints, admin.id, level)
    status, made = ask(checkpoints, admin, 87)
    assert status == 200, made
    lose(checkpoints, admin.id, lost)
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == ("refused", "rights_lost")
    assert writer.calls == []


@LOST
def test_an_admin_whose_right_ended_in_the_merge_queue_is_taken_out_of_it(checkpoints: Checkpoints, lost: str) -> None:
    """The same while the request waits in GitHub's merge queue: out of the queue first, then refused, never written
    again."""
    admin = checkpoints.scene.admin
    pull(checkpoints, 93)
    engine, writer = Engine(), Writer(answer="enqueued")
    policy.configure(assessor=engine)
    made = ask(checkpoints, admin, 93)[1]
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == ("queued", "enqueued")
    lose(checkpoints, admin.id, lost)
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == ("refused", "rights_lost")
    assert writer.dequeued == [made["id"]]
    assert len(writer.calls) == 1  # the enqueue alone


@pytest.mark.parametrize("level", ["read", None])
def test_an_admin_asks_merges_and_cancels_without_write_access_of_their_own(
    checkpoints: Checkpoints, level: str | None
) -> None:
    """Two admins do not differ by the workgroups each has joined. Red on the old state (`403 forbidden`)."""
    admin = checkpoints.scene.admin
    access(checkpoints, admin.id, level)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    pull(checkpoints, 94)
    status, made = ask(checkpoints, admin, 94)
    assert (status, made["grant_id"], made["actor_id"]) == (200, None, admin.id)
    status, cancelled = error(admin.browser.post(f"{requests_path(checkpoints)}/{made['id']}/cancel", json={}))
    assert (status, cancelled["state"]) == (200, "cancelled")
    again = ask(checkpoints, admin, 94)[1]
    assert run(checkpoints, engine, writer) == 1
    assert state(checkpoints, again["id"])[:2] == ("merged", None)
    assert writer.calls == [(again["id"], HEAD, "squash")]


@pytest.mark.parametrize(("name", "expected"), [("admin", ("merged", None)), ("member", ("refused", "rights_lost"))])
def test_under_a_grant_the_role_stands_for_write_access_too(
    checkpoints: Checkpoints, name: str, expected: tuple[str, str | None]
) -> None:
    """Into a release branch of the organization's list an admin still needs the grant, but no write access; without the
    role the grant alone never replaces `wg:write`."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin
    desk.execute("UPDATE hub.org_release_branches SET branches = %s WHERE org_id = %s", ["trunk"], desk.org)
    access(checkpoints, admin.id, "read")
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    pull(checkpoints, 95, base="trunk")
    held = grant(checkpoints, admin.id, base="trunk")[1]
    status, made = ask(checkpoints, admin, 95, base="trunk")
    assert (status, made["grant_id"]) == (200, held["id"])
    role(checkpoints, admin.id, name)
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == expected


def test_an_archived_or_unknown_workgroup_takes_no_request_of_an_admin(checkpoints: Checkpoints) -> None:
    admin = checkpoints.scene.admin
    pull(checkpoints, 96)
    made = ask(checkpoints, admin, 96)[1]
    path = requests_path(checkpoints)
    unknown = f"/v1/workgroups/{new_id()}/merge-requests/{made['id']}/cancel"
    assert error(admin.browser.post(unknown, json={})) == (404, {"error": "not_found"})
    archive(checkpoints)
    assert ask(checkpoints, admin, 96) == (403, {"error": "forbidden"})
    assert error(admin.browser.post(f"{path}/{made['id']}/cancel", json={})) == (403, {"error": "forbidden"})


def test_an_admins_request_names_no_grant_so_its_revoke_stops_nothing(checkpoints: Checkpoints) -> None:
    admin = checkpoints.scene.admin
    pull(checkpoints, 88)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    held = grant(checkpoints, admin.id)[1]
    made = ask(checkpoints, admin, 88)[1]
    assert made["grant_id"] is None
    assert error(admin.browser.post(f"{grants_path(checkpoints)}/{held['id']}/revoke", json={}))[0] == 200
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[0] == "merged"


def test_an_admins_own_agents_ask_like_the_admin_and_a_session_never(checkpoints: Checkpoints) -> None:
    """ADR-1750: the local agent and the hosted orchestrator have their person's rights; a session has not."""
    admin = checkpoints.scene.admin.id
    for number, client in ((89, local_client(checkpoints, admin)), (90, hosted_client(checkpoints, admin))):
        pull(checkpoints, number)
        status, made = ask(checkpoints, client, number)
        assert (status, made["grant_id"], made["actor_id"]) == (200, None, admin)
    pull(checkpoints, 91)
    agent = session_client(checkpoints, admin)
    assert ask(checkpoints, agent, 91) == (403, {"error": "mode_needs_instruction"})


def test_the_session_of_an_admin_still_needs_a_grant(checkpoints: Checkpoints, ops: Ops) -> None:
    """`github.merge` (ADR-1905): the task owner is an admin, whose own request would need none."""
    owner = checkpoints.scene.writer
    role(checkpoints, owner.id, "admin")
    session = finished(checkpoints, ops)
    _operation, answer = merge(ops, session)
    assert answer == {"state": "accepted", "merge_request": {"error": "rights_denied", "reason": "no_grant"}}
    made = grant(checkpoints, owner.id)[1]
    _operation, answer = merge(ops, session)
    assert answer["merge_request"]["merge_request"]["grant_id"] == made["id"]


@pytest.mark.parametrize(
    ("origin", "base", "stored"),
    [("api", "develop", True), ("api", "staging", False), ("api", "Main", False), ("release", "develop", False)],
)
def test_the_table_keeps_a_request_without_a_grant_only_outside_a_release_base(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], origin: str, base: str, stored: bool
) -> None:
    """The check of migration `20261229150000_admin_merge_request`, beneath every path of the code."""
    desk = checkpoints.outbox.desk
    statement = (
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', 92, %s, %s, 'user', %s,"
        " %s, 'without-a-grant', 'queued', now(), now())"
    )
    values = (uuid7(), desk.org, desk.wg, base, HEAD, checkpoints.scene.admin.id, origin)
    if stored:
        owner.execute(statement, values)
        return
    with pytest.raises(psycopg.errors.CheckViolation, match="merge_request_check1"):
        owner.execute(statement, values)


@switched_off
def test_switched_off_no_manager_route_and_no_target_filter(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    assert error(scene_.admin.browser.get(managers_path(checkpoints)))[0] == 404
    body = {"person_id": scene_.writer.id}
    assert error(scene_.admin.browser.post(managers_path(checkpoints), json=body))[0] == 404
    audit = f"/v1/orgs/{scene_.org}/audit"
    assert error(scene_.admin.browser.get(audit, params={"target": "x"}, extensions=NOT_CONTRACT))[0] == 400
