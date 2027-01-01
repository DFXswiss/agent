"""U-HUB-automerge (ADR-1433): a person's merge order, set centrally on the hub, makes the hub merge every covered pull
request once the mechanical conditions of auto-merge hold - without a class, which the hub never judges - and no
session sets or ends an order (`agent_hub.automerge.orders`, `agent_hub.automerge.store`).

Red on the old state: no route, no record; a head in no class always waited `not_eligible`, so the hub merged no bug fix
and no feature, whatever a person wanted."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import orders, store
from agent_hub.automerge.conditions import Conditions, Facts, first_missing
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.automerge.test_decision import (
    OTHER_FACTS,
    company,
    decided,
    facts,
    hosted_agent,
    merge_item,
    session_agent,
    setting,
    shown,
    switch,
)
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.kept import history
from tests.platform.hub.merging.test_merge_requests import _beside_a_change as beside_a_change
from tests.platform.hub.merging.test_merge_requests import _while_held as while_held
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

REPO = "Invented-Org/invented-core"
"""The core repository of the tests' link (`support.core`), in another case: an order names it in any case."""
UNCLASSED = {"change_class": "none"}
"""A head in no class: a bug fix or a feature, which the hub never tells apart."""


def orders_path(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/merge-orders"


def order(checkpoints: Checkpoints, actor: Any = None, **body: Any) -> tuple[int, Any]:
    """`POST .../merge-orders` by `actor` (the admin by default)."""
    who = actor or checkpoints.scene.admin
    return error(who.browser.post(orders_path(checkpoints), json=body))


def end(checkpoints: Checkpoints, ident: str, actor: Any = None) -> tuple[int, Any]:
    who = actor or checkpoints.scene.admin
    return error(who.browser.post(f"{orders_path(checkpoints)}/{ident}/end", json={}))


def admin_session_agent(checkpoints: Checkpoints, session: str) -> Any:
    """A client of an agent of the admin whose pairing belongs to `session` (as `test_decision.session_agent`)."""
    hub = checkpoints.outbox.hub
    agent = stored_agent(hub, UUID(checkpoints.scene.admin.id))
    checkpoints.outbox.desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        checkpoints.outbox.device.id,
        secrets.token_bytes(64),
        agent.agent_id,
    )
    return agent.client(hub)


def test_the_admins_hosted_orchestrator_sets_and_ends_an_order(checkpoints: Checkpoints) -> None:
    """ADR-1528: the hosted orchestrator of an admin sets and ends a merge order for its admin, through the routes and
    audited as the admin's; an ordinary session's agent of the same admin is refused `mode_needs_instruction`."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    _task, session = scene(checkpoints)
    person = scene_.writer.id
    agent = admin_session_agent(checkpoints, session)
    refused = error(agent.post(orders_path(checkpoints), json={"person_id": person, "repo": REPO}))
    assert refused == (403, {"error": "mode_needs_instruction"})
    hosted = hosted_agent(checkpoints, session, agent)
    status, made = error(hosted.post(orders_path(checkpoints), json={"person_id": person, "repo": REPO}))
    assert (status, made["set_by"]) == (200, scene_.admin.id)
    status, ended = error(hosted.post(f"{orders_path(checkpoints)}/{made['id']}/end", json={}))
    assert (status, ended["ended_by"]) == (200, scene_.admin.id)
    assert [
        row[0] for row in desk.rows("SELECT actor_id::text FROM hub.audit WHERE action = %s", orders.AUDIT_SET)
    ] == [scene_.admin.id]
    assert len(audit_rows(desk, orders.AUDIT_END)) == 1


def owner(checkpoints: Checkpoints, task: str) -> str:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", task)
    return str(found)


def candidate(checkpoints: Checkpoints) -> tuple[str, str]:
    """A watched link left `inherit` in a workgroup with its merge account: `(task, task owner)`."""
    task, _session = scene(checkpoints)
    assert switch(checkpoints, identity=company(checkpoints))[0] == 200
    return task, owner(checkpoints, task)


def test_a_covered_pull_request_in_no_class_is_merged_by_the_hub(checkpoints: Checkpoints) -> None:
    """Goal 1 and 5 of ADR-1433: without an order a head in no class waits `not_eligible`; the person's order covers the
    link and the hub orders the merge on the same mechanical facts - no class needed."""
    desk = checkpoints.outbox.desk
    _task, person = candidate(checkpoints)
    [waiting] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert (waiting["state"], waiting["reason"], waiting["attempt"]) == ("waiting", "not_eligible", None)
    status, body = order(checkpoints, person_id=person, repo=REPO)
    assert status == 200, body
    assert (body["person_id"], body["repo"], body["base"], body["until"]) == (person, REPO.lower(), "develop", None)
    assert (body["set_by"], body["ended_by"], body["ended_at"]) == (checkpoints.scene.admin.id, None, None)
    assert shown(checkpoints)["merge_order"] == body["id"]
    [found] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS, **UNCLASSED)))
    # every condition holds: for the hub's executor only (WP-29a, RG-04), which these tests do not run
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None), found
    # the audit of the decision names the order in place of the class
    rows = audit_rows(desk, store.AUDIT)
    assert (rows[-1][3]["event"], rows[-1][3]["reason"]) == ("waiting", "executor_unavailable")
    assert rows[-1][3]["merge_order"] == body["id"]
    assert "change_class" not in rows[-1][3]
    assert "class_reason" not in rows[-1][3]
    # the person's order is audited
    [(kind, actor, _target, detail)] = [
        (row[0], str(row[1]), row[2], row[3]) for row in audit_rows(desk, orders.AUDIT_SET)
    ]
    assert (kind, actor) == ("user", checkpoints.scene.admin.id)
    assert detail == {"person_id": person, "until": None}


def test_a_covered_link_still_needs_every_mechanical_condition(checkpoints: Checkpoints) -> None:
    """The order lifts only the class: a Review 2 with a defect, a protected path or a release base still hold it."""
    _task, person = candidate(checkpoints)
    assert order(checkpoints, person_id=person, repo=REPO)[0] == 200
    for changes, reason in (
        ({"review2": "defects"}, "review2"),
        ({"protected": True}, "protected_path"),
        ({"base_release": True}, "release_base"),
        ({"mergeable": False}, "not_mergeable"),
    ):
        [found] = decided(checkpoints, merge_item(facts(**UNCLASSED, **changes)))
        assert (found["state"], found["reason"], found["attempt"]) == ("waiting", reason, None), changes


def test_a_covered_link_set_off_is_not_merged(checkpoints: Checkpoints) -> None:
    """A person's `off` on the link wins over the order (ADR-1433 goal 1)."""
    _task, person = candidate(checkpoints)
    assert order(checkpoints, person_id=person, repo=REPO)[0] == 200
    assert setting(checkpoints, "off")[0] == 200
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["attempt"] is None
    assert shown(checkpoints)["effective"] is False


def test_an_order_covers_only_its_person_repository_base_and_time(checkpoints: Checkpoints) -> None:
    """An order of another person, another repository or another base, one ended, and one whose end lies before the pull
    request was opened cover nothing: the head waits `not_eligible`."""
    desk = checkpoints.outbox.desk
    _task, person = candidate(checkpoints)
    other = checkpoints.scene.admin.id
    for body in (
        {"person_id": other, "repo": REPO},
        {"person_id": person, "repo": "invented-org/other"},
        {"person_id": person, "repo": REPO, "base": "next"},
        {"person_id": person, "repo": REPO, "until": "2000-01-01T00:00:00.000Z"},
    ):
        assert order(checkpoints, **body)[0] == 200, body
    status, ended = order(checkpoints, person_id=person, repo=REPO)
    assert status == 200
    assert end(checkpoints, ended["id"])[0] == 200
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert (found["state"], found["reason"]) == ("waiting", "not_eligible")
    assert "merge_order" not in shown(checkpoints)
    # a head in a class merges without an order, as before
    [classed] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))
    assert (classed["state"], classed["reason"]) == ("waiting", "executor_unavailable")
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_order WHERE ended_at IS NULL") == [(4,)]


def test_only_an_admin_sets_and_ends_an_order_and_never_a_session(checkpoints: Checkpoints) -> None:
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    _task, session = scene(checkpoints)
    person = scene_.writer.id
    for actor in (scene_.writer, scene_.reader):
        assert order(checkpoints, actor, person_id=person, repo=REPO)[0] == 403
    assert order(checkpoints, scene_.stranger, person_id=person, repo=REPO)[0] in (403, 404)
    # an agent whose pairing belongs to a session is refused (its person is no admin here: the route's right first)
    agent = session_agent(checkpoints, session)
    assert error(agent.post(orders_path(checkpoints), json={"person_id": person, "repo": REPO}))[0] == 403
    # and a session is refused even when its person is an admin, as for a link's setting other than `off`
    admin, wg, now = UUID(scene_.admin.id), UUID(scene_.wg), desk.hub.clock()
    with desk.hub.pool.connection() as connection, pytest.raises(HubError) as raised:
        orders.create(
            connection, admin, wg, person=UUID(person), repo=REPO, base="develop", until=None, now=now, session=True
        )
    assert raised.value.code == "mode_needs_instruction"
    # never a release base, only an active member, a repository and a known workgroup
    assert order(checkpoints, person_id=person, repo=REPO, base="Main") == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/base"]}},
    )
    assert order(checkpoints, person_id=uuid7(), repo=REPO) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/person_id"]}},
    )
    off_contract = scene_.admin.browser.post(
        orders_path(checkpoints), json={"person_id": person, "repo": "no-slash"}, extensions=NOT_CONTRACT
    )
    assert off_contract.status_code == 400
    unknown = scene_.admin.browser.post(
        f"/v1/workgroups/{new_id()}/merge-orders", json={"person_id": person, "repo": REPO}
    )
    assert unknown.status_code == 404
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_order") == [(0,)]
    # set, the same again changes nothing, ended, ended again changes nothing; the row stays (E-66)
    status, first = order(checkpoints, person_id=person, repo=REPO, until="2099-01-01T00:00:00.000Z")
    assert (status, first["until"]) == (200, "2099-01-01T00:00:00.000Z")
    assert order(checkpoints, person_id=person, repo=REPO, until="2099-01-01T00:00:00.000Z") == (200, first)
    assert error(agent.post(f"{orders_path(checkpoints)}/{first['id']}/end", json={}))[0] == 403
    with desk.hub.pool.connection() as connection, pytest.raises(HubError) as raised:
        orders.end(connection, admin, wg, UUID(first["id"]), now=now, session=True)
    assert raised.value.code == "mode_needs_instruction"
    assert end(checkpoints, first["id"], scene_.writer)[0] == 403
    assert end(checkpoints, new_id())[0] == 404
    status, ended = end(checkpoints, first["id"])
    assert (status, ended["ended_by"]) == (200, scene_.admin.id)
    assert end(checkpoints, first["id"]) == (200, ended)
    status, listed = error(scene_.reader.browser.get(orders_path(checkpoints)))
    assert (status, listed) == (200, {"orders": [ended], "cut": False})
    assert len(audit_rows(desk, orders.AUDIT_SET)) == 1
    assert len(audit_rows(desk, orders.AUDIT_END)) == 1
    kept = history(desk.hub.pool, "auto_merge_order")
    assert [(op, old["ended_at"], kind) for op, _key, old, kind, _sel in kept] == [("update", None, "wg")]
    # at most `MAX_OPEN` open orders, and none on an archived workgroup
    for index in range(orders.MAX_OPEN):
        assert order(checkpoints, person_id=person, repo=f"invented-org/repo-{index}")[0] == 200
    assert order(checkpoints, person_id=person, repo="invented-org/one-more") == (
        400,
        {"error": "request_invalid", "detail": {"pointers": [""]}},
    )
    desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", scene_.wg)
    assert order(checkpoints, person_id=person, repo="invented-org/archived")[0] == 403


def test_the_end_of_an_ended_order_takes_no_row_lock(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4 (violation V22): the end of an ended order took its row `FOR UPDATE` before it found nothing
    to change - a write transaction with a durable commit of a row lock alone. It is answered from a read: it answers
    while another transaction holds the row, and writes no audit row of its own."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    status, made = order(checkpoints, person_id=scene_.writer.id, repo=REPO)
    assert status == 200, made
    status, ended = end(checkpoints, made["id"])
    assert status == 200, ended
    [(audits,)] = desk.rows("SELECT count(*) FROM hub.audit")
    repeated = while_held(
        checkpoints,
        "SELECT 1 FROM hub.auto_merge_order WHERE id = %s FOR UPDATE",
        (made["id"],),
        lambda: end(checkpoints, made["id"]),
    )
    assert repeated == (200, ended)
    # the guard's rows of unchanged repeats (`agent_hub.http.writelog`, windowed) alone, no end of an order
    added = desk.rows("SELECT action FROM hub.audit ORDER BY seq OFFSET %s", audits)
    assert {row[0] for row in added} <= {"request.write"}, added
    assert len(audit_rows(desk, orders.AUDIT_END)) == 1


def test_an_order_ended_between_the_read_and_the_lock_stays_as_it_was_ended(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4: an order to end is locked and read again; one another transaction ended between the two
    reads is waited for and kept as that transaction ended it - the request answers it unchanged and audits nothing."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    status, made = order(checkpoints, person_id=scene_.writer.id, repo=REPO)
    assert status == 200, made
    now = checkpoints.outbox.hub.clock()
    status, answer = beside_a_change(
        checkpoints,
        "UPDATE hub.auto_merge_order SET ended_by = %s, ended_at = %s WHERE id = %s",
        (scene_.writer.id, now, made["id"]),
        lambda: end(checkpoints, made["id"]),
    )
    assert (status, answer["ended_by"]) == (200, scene_.writer.id)  # the other transaction's end, kept
    assert audit_rows(desk, orders.AUDIT_END) == []


def test_the_list_is_bounded_every_open_order_and_the_newest_ended_ones(checkpoints: Checkpoints) -> None:
    """`GET .../merge-orders` answers every open order and the newest `ENDED_SHOWN` ended ones, newest first, and
    says `cut` when older ended orders were left out; nothing is deleted (E-66)."""
    scene_, desk = checkpoints.scene, checkpoints.outbox.desk
    scene(checkpoints)
    person = scene_.writer.id
    status, kept = order(checkpoints, person_id=person, repo="invented-org/open")
    assert status == 200
    for index in range(orders.ENDED_SHOWN):
        desk.execute(
            "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at, ended_by,"
            " ended_at) VALUES (%s, %s, %s, %s, %s, 'develop', %s, now() - make_interval(secs => %s), %s, now())",
            uuid7(),
            scene_.org,
            scene_.wg,
            person,
            f"invented-org/ended-{index}",
            scene_.admin.id,
            index + 10,
            scene_.admin.id,
        )
    status, listed = error(scene_.reader.browser.get(orders_path(checkpoints)))
    assert (status, listed["cut"], len(listed["orders"])) == (200, False, orders.ENDED_SHOWN + 1)
    # one more ended order, older than every other: it is left out and the answer says so
    desk.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at, ended_by,"
        " ended_at) VALUES (%s, %s, %s, %s, 'invented-org/oldest', 'develop', %s, now() - interval '1 day', %s,"
        " now())",
        uuid7(),
        scene_.org,
        scene_.wg,
        person,
        scene_.admin.id,
        scene_.admin.id,
    )
    status, listed = error(scene_.reader.browser.get(orders_path(checkpoints)))
    assert (status, listed["cut"], len(listed["orders"])) == (200, True, orders.ENDED_SHOWN + 1)
    repos = [found["repo"] for found in listed["orders"]]
    assert "invented-org/oldest" not in repos
    assert kept["id"] in [found["id"] for found in listed["orders"]]
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_order") == [(orders.ENDED_SHOWN + 2,)]


def test_an_order_lifts_only_the_author_and_the_class() -> None:
    """`conditions.first_missing` with a covering order: never `not_admin` or `not_eligible`, the rest as before."""
    now = datetime(2026, 12, 16, tzinfo=UTC)
    found = Facts(
        head_key="h",
        facts_key="f",
        open=True,
        draft=False,
        fork=False,
        draft_hold="none",
        base_listed=True,
        base_release=False,
        base_default=True,
        base_excluded=False,
        base_release_rule=False,
        guard="success",
        review2="clean",
        checks="success",
        migrations="success",
        mergeable=True,
        changes_requested=False,
        criteria=True,
        protected=False,
        rules_files="none",
        approvals=0,
        named_checks="none",
        head_at=now,
        change_class="none",
        review1="clean",
        head_release=False,
        wording=True,
        merge_methods=("squash",),
        from_admin=True,
    )
    assert first_missing(found, Conditions(), now, enabled=True, account=True) == "not_eligible"
    assert first_missing(found, Conditions(merge_order=True), now, enabled=True, account=True) is None
    members = Facts(**{**found.__dict__, "from_admin": False})
    assert first_missing(members, Conditions(), now, enabled=True, account=True) == "not_admin"
    assert first_missing(members, Conditions(merge_order=True), now, enabled=True, account=True) is None
    held = Facts(**{**found.__dict__, "review1": "defects"})
    assert first_missing(held, Conditions(merge_order=True), now, enabled=True, account=True) == "review1"
