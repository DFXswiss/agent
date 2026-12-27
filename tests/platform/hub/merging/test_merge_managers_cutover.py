"""U-HUB-merging (ADR-1660, owner decision of 2026-12-18): the cutover from admin-set grants to merge managers.

On a hub that ran #1660 the organization has grants an admin set and no merge manager yet. These tests start from
exactly that state: the old grants keep covering requests and stay listed and revocable with the same shapes, an admin
appoints the first manager (also themself) and nothing else is needed, the writes of grants and the freeze answer
`not_merge_manager` until then while every member still reads the freeze, and neither a session's refusal nor the hub's
own automatic paths depend on a merge manager.

Red on the old state: an admin set grants and froze merges (`org:admin`); there was no manager to bootstrap."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy, requests
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import (
    HEAD,
    REPO,
    Engine,
    Writer,
    ask,
    freeze_path,
    grants_path,
    managers_path,
    open_order,
    own,
    pull,
    requests_path,
    session_client,
)
from tests.platform.hub.merging.test_executor import run, state
from tests.platform.hub.merging.test_handoff_conditions import account

NOT_MANAGER = (403, {"error": "forbidden", "detail": {"reason": "not_merge_manager"}})
GRANT_KEYS = {"id", "person_id", "repo", "base", "release", "until", "set_by", "set_at", "revoked_by", "revoked_at"}
"""The fields of a grant as #1660 answers it (`objects.json#/$defs/merge_grant`), unchanged by this change."""
REQUEST_KEYS = {
    "id",
    "repo",
    "number",
    "base",
    "head_sha",
    "actor_kind",
    "actor_id",
    "origin",
    "grant_id",
    "order_id",
    "policy_version",
    "idempotency_key",
    "state",
    "reason",
    "cancel_requested",
    "attempts",
    "merge_sha",
    "created_at",
    "updated_at",
    "ended_at",
    "blockers",  # ADR-1822: additive, null unless the request was refused
}
FREEZE_KEYS = {"frozen", "set_by", "set_at"}


def old_grant(checkpoints: Checkpoints, person: str) -> str:
    """A grant as an admin set it under #1660 (before merge managers existed): the row alone, written directly."""
    desk, ident = checkpoints.outbox.desk, uuid7()
    desk.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'develop', false, %s, now())",
        ident,
        desk.org,
        desk.wg,
        person,
        checkpoints.scene.admin.id,
    )
    return str(ident)


def no_manager(checkpoints: Checkpoints) -> None:
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.merge_manager") == [(0,)]


def test_a_grant_set_before_the_cutover_stays_valid_listed_and_revocable(checkpoints: Checkpoints) -> None:
    """(a) A grant an admin set under #1660 covers its person's requests, the executor merges them, the list answers it
    with the same fields, and a manager appointed later revokes it - nobody re-sets it."""
    scene_ = checkpoints.scene
    grant = old_grant(checkpoints, scene_.writer.id)
    no_manager(checkpoints)
    pull(checkpoints, 71)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)  # the request is pinned to the engine's policy version
    status, made = ask(checkpoints, scene_.writer, 71)
    assert (status, made["grant_id"], made["state"]) == (200, grant, "queued")
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[0] == "merged"  # the executor's revalidation never asks who set the grant
    status, listed = error(scene_.reader.browser.get(grants_path(checkpoints)))
    assert status == 200
    [shown] = listed["grants"]
    assert (set(shown), shown["id"], shown["set_by"], shown["revoked_at"]) == (
        GRANT_KEYS,
        grant,
        scene_.admin.id,
        None,
    )
    revoke = f"{grants_path(checkpoints)}/{grant}/revoke"
    assert error(scene_.admin.browser.post(revoke, json={})) == NOT_MANAGER  # no manager yet
    body = {"person_id": scene_.admin.id}
    assert error(scene_.admin.browser.post(managers_path(checkpoints), json=body))[0] == 200
    status, revoked = error(scene_.admin.browser.post(revoke, json={}))
    assert (status, set(revoked), revoked["revoked_by"], revoked["set_by"]) == (
        200,
        GRANT_KEYS,
        scene_.admin.id,
        scene_.admin.id,
    )


def test_the_routes_of_1660_keep_their_shapes_and_gain_only_can_manage(checkpoints: Checkpoints) -> None:
    """(b) The bodies the clients already send are taken as before, and every answer has #1660's fields; the two reads
    add `can_manage` alone (the checkpoints client also checks each answer against the contracts)."""
    scene_ = checkpoints.scene
    admin = scene_.admin.browser
    assert error(admin.post(managers_path(checkpoints), json={"person_id": scene_.admin.id}))[0] == 200
    pull(checkpoints, 72)
    body = {"person_id": scene_.writer.id, "repo": REPO, "base": "develop"}  # #1660's body, unchanged
    status, made = error(admin.post(grants_path(checkpoints), json=body))
    assert (status, set(made)) == (200, GRANT_KEYS)
    status, listed = error(scene_.reader.browser.get(grants_path(checkpoints)))
    assert (status, set(listed)) == (200, {"grants", "cut", "can_manage"})
    status, request = ask(checkpoints, scene_.writer, 72)
    assert (status, set(request)) == (200, REQUEST_KEYS)
    status, listed = error(scene_.reader.browser.get(requests_path(checkpoints)))
    assert (status, set(listed), set(listed["requests"][0])) == (200, {"requests", "cut"}, REQUEST_KEYS)
    status, frozen = error(admin.put(freeze_path(checkpoints), json={"frozen": True}))
    assert (status, set(frozen)) == (200, FREEZE_KEYS)  # the answer of the write stays `merge_freeze`
    status, shown = error(scene_.reader.browser.get(freeze_path(checkpoints)))
    assert (status, set(shown)) == (200, FREEZE_KEYS | {"can_manage"})
    status, revoked = error(admin.post(f"{grants_path(checkpoints)}/{made['id']}/revoke", json={}))
    assert (status, set(revoked)) == (200, GRANT_KEYS)


def test_at_the_cutover_an_admin_appoints_the_first_manager_and_nothing_else_is_needed(
    checkpoints: Checkpoints,
) -> None:
    """(c) With no manager: grant set and revoke and the freeze write answer `not_merge_manager` (the admin too), every
    member still reads the freeze; the admin appoints themself and may then set grants and freeze at once."""
    scene_ = checkpoints.scene
    admin = scene_.admin.browser
    no_manager(checkpoints)
    grant = old_grant(checkpoints, scene_.reader.id)
    body = {"person_id": scene_.writer.id, "repo": REPO, "base": "develop"}
    for actor in (scene_.admin, scene_.writer):
        assert error(actor.browser.post(grants_path(checkpoints), json=body)) == NOT_MANAGER
        assert error(actor.browser.post(f"{grants_path(checkpoints)}/{grant}/revoke", json={})) == NOT_MANAGER
        assert error(actor.browser.put(freeze_path(checkpoints), json={"frozen": True})) == NOT_MANAGER
    for actor in (scene_.admin, scene_.writer, scene_.reader):
        shown = error(actor.browser.get(freeze_path(checkpoints)))
        assert shown == (200, {"frozen": False, "set_by": None, "set_at": None, "can_manage": False})
    status, appointed = error(admin.post(managers_path(checkpoints), json={"person_id": scene_.admin.id}))
    assert (status, appointed["person_id"], appointed["set_by"]) == (200, scene_.admin.id, scene_.admin.id)
    assert error(admin.post(grants_path(checkpoints), json=body))[0] == 200
    assert error(admin.post(f"{grants_path(checkpoints)}/{grant}/revoke", json={}))[0] == 200
    assert error(admin.put(freeze_path(checkpoints), json={"frozen": True}))[1]["frozen"] is True
    assert error(scene_.reader.browser.get(freeze_path(checkpoints)))[1]["can_manage"] is False


def test_neither_a_session_nor_the_hubs_own_paths_need_a_merge_manager(checkpoints: Checkpoints) -> None:
    """(d) A session's request is refused `mode_needs_instruction` as under #1660, with or without a manager;
    auto-merge, a merge order and the coordinator enqueue and merge with no manager in the organization (the
    coordinator needs the workgroup's merge account, `requests.coordinator_hold`)."""
    scene_, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    no_manager(checkpoints)
    pull(checkpoints, 73)
    agent = session_client(checkpoints, scene_.admin.id)
    assert ask(checkpoints, agent, 73) == (403, {"error": "mode_needs_instruction"})
    account(checkpoints)
    order = UUID(open_order(checkpoints))
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)  # each request is pinned to the engine's policy version
    made: dict[str, Any] = {}
    for number, origin in ((74, "auto_merge"), (75, "merge_order"), (76, "coordinator")):
        own(checkpoints, number, pull(checkpoints, number))
        extra = {"order": order} if origin == "merge_order" else {}
        with hub.pool.connection() as connection, connection.transaction():
            made[origin] = requests.enqueue_automatic(
                connection,
                UUID(str(desk.wg)),
                origin=origin,
                repo=REPO,
                number=number,
                base="develop",
                head_sha=HEAD,
                key=f"cutover-{number}",
                now=hub.clock(),
                **extra,
            )
    for _ in made:
        run(checkpoints, engine, writer)
    assert {origin: state(checkpoints, body["id"])[0] for origin, body in made.items()} == {
        "auto_merge": "merged",
        "merge_order": "merged",
        "coordinator": "merged",
    }
    no_manager(checkpoints)
