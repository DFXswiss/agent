"""U-HUB-merging (ADR-1660, amendment of 2026-12-29): every admin of an organization has the same means.

An active admin sets and revokes grants and freezes by the role, without an appointment, and asks the hub to merge into
a base that is no release branch without a grant; the executor asks the same again right before the write. A release
branch - `staging`, `main` or a name of the organization's own list - still needs a grant, a member still needs one
everywhere, and so does the session of an admin.

Red on the old state: of two admins only the one with a row of `hub.merge_manager` could set a grant (`not_merge_manager`
for the other), and an admin without a grant was refused `no_grant`."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy
from tests.platform.hub.contexts.support import Checkpoints, error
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
    managers_path,
    pull,
    session_client,
)
from tests.platform.hub.merging.test_executor import run, state
from tests.platform.hub.merging.test_session_merge import finished, merge
from tests.platform.hub.operations.support import Ops

NO_GRANT = (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})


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


@pytest.mark.parametrize("lost", ["role", "branch"])
def test_an_admin_whose_right_ended_while_queued_merges_nothing(checkpoints: Checkpoints, lost: str) -> None:
    """The executor asks again right before the write: the role is gone, or the base became a release branch."""
    desk, admin = checkpoints.outbox.desk, checkpoints.scene.admin
    pull(checkpoints, 87)
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    made = ask(checkpoints, admin, 87)[1]
    if lost == "role":
        role(checkpoints, admin.id, "member")
    else:
        desk.execute("UPDATE hub.org_release_branches SET branches = %s WHERE org_id = %s", ["develop"], desk.org)
    run(checkpoints, engine, writer)
    assert state(checkpoints, made["id"])[:2] == ("refused", "rights_lost")
    assert writer.calls == []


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
