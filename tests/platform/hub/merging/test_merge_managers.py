"""U-HUB-merging (ADR-1660, owner decision of 2026-12-18): a dedicated right sets merge grants and freezes merges.

An admin appoints and ends merge managers, never a session; only a live merge manager who is an active member sets and
revokes grants and freezes and thaws - an admin who is no manager is refused `403 forbidden` with the reason
`not_merge_manager`; an ended manager loses the right at once and the grants the manager set stay; `can_manage` tells a
client whom the hub allows; the org audit filters by its target.

Red on the old state: every admin set grants and froze merges (`org:admin`), and no route named the managers."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.audit import query
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.merging import managers
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.merging.support import (
    REPO,
    ask,
    freeze_path,
    grant,
    grants_path,
    manage,
    managers_path,
    pull,
    session_client,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

NOT_MANAGER = (403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})


def grant_body(person: str, base: str = "develop") -> dict[str, str]:
    return {"person_id": person, "repo": REPO, "base": base}


def test_an_admin_who_is_no_merge_manager_sets_no_grant_and_no_freeze(checkpoints: Checkpoints) -> None:
    """The owner decision: org admin alone is no longer enough for grants, revokes and the freeze."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    admin = scene_.admin.browser
    assert error(admin.post(grants_path(checkpoints), json=grant_body(scene_.writer.id))) == NOT_MANAGER
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True})) == NOT_MANAGER
    made = grant(checkpoints, scene_.writer.id)[1]  # through a manager: the admin appointed first
    ended = error(admin.post(f"{managers_path(checkpoints)}/{manage(checkpoints)['id']}/end", json={}))
    assert ended[0] == 200, ended
    revoke = f"{grants_path(checkpoints)}/{made['id']}/revoke"
    assert error(admin.post(revoke, json={})) == NOT_MANAGER
    assert desk.rows("SELECT count(*) FROM hub.merge_freeze") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.merge_grant WHERE revoked_at IS NULL") == [(1,)]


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
        assert error(actor.browser.get(grants_path(checkpoints)))[1]["can_manage"] is False
        assert error(actor.browser.get(freeze_path(checkpoints)))[1]["can_manage"] is False
        assert error(actor.browser.get(managers_path(checkpoints)))[1]["can_manage"] is False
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
    assert error(admin.get(grants_path(checkpoints)))[1]["can_manage"] is False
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
    """Review 2 of #1687 (ADR-1191): a list with `target` reads at most `TARGET_SCAN` rows of the target; a page that
    the window did not fill says where to go on (`next_before`), so every filter combination finds every row, and
    `next_before` null is still the end. A leaf action narrows the window itself; a group does not."""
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
    assert pages() == [[revoke], [made], []]
    assert pages(action="workgroup") == [[revoke], [made], []]  # a group reads the target's window, then filters
    assert pages(action=made) == [[made], []]  # a leaf action takes only its own rows into the window
    assert pages(wg=new_id()) == [[], [], []]  # nothing matches, and the list still ends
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


@switched_off
def test_switched_off_no_manager_route_and_no_target_filter(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    assert error(scene_.admin.browser.get(managers_path(checkpoints)))[0] == 404
    body = {"person_id": scene_.writer.id}
    assert error(scene_.admin.browser.post(managers_path(checkpoints), json=body))[0] == 404
    audit = f"/v1/orgs/{scene_.org}/audit"
    assert error(scene_.admin.browser.get(audit, params={"target": "x"}, extensions=NOT_CONTRACT))[0] == 400
