"""U-HUB-support (ADR-096, KOR-56): the support roster from the platform log, releases of a workgroup to support in
the membership log, what a support person may read and write at the hub, revocation with rotation, a person leaving
support, audit and notifications."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from agent_hub.audit.chain import append_audits, brief_audit_lock, try_audit_lock, wait_audit_lock
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.db.pool import transaction
from agent_hub.jobs import runner
from agent_hub.log.verify import verify_log
from agent_hub.monitor import routes as monitor_routes
from agent_hub.orgs import logs, rights
from agent_hub.support import jobs, notify, people, projections, store
from agent_hub.support import routes as support_routes
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measuring.support import Heard, heard
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.walking import refused, walk

Json = dict[str, Any]


def release(desk: Desk, by: Actor, access: str, people: list[Actor], *, epochs: int = 1) -> Any:
    """`support_grant` with the wraps of every epoch to the people and the `support.info` event, in one batch."""
    draft, wg = desk.scene.draft, desk.wg
    draft.add("support_grant", by, wg=wg, access=access)
    wraps = [wrap for epoch in range(1, epochs + 1) for wrap in draft.wraps(by, "wg", wg, epoch, people)]
    info = draft.event(by, "support.info", scope="wg", scope_id=wg, epoch=epochs, wg=wg)
    return draft.post(by, wraps, [info])


def readers(desk: Desk) -> list[Actor]:
    scene = desk.scene
    return [scene.admin, scene.writer, scene.reader, scene.device, scene.other_device]


def revoke(desk: Desk, by: Actor, *, rotate: bool = True, epoch: int = 2) -> Any:
    draft, wg = desk.scene.draft, desk.wg
    draft.add("support_revoke", by, wg=wg)
    if not rotate:
        return draft.post(by)
    draft.add("rotate", by, scope="wg", scope_id=wg, epoch=epoch)
    return draft.post(by, draft.wraps(by, "wg", wg, epoch, readers(desk)))


def kinds(desk: Desk, recipient: Actor, kind: str) -> list[tuple[Any, ...]]:
    return desk.rows(
        "SELECT ref, wg_id FROM hub.notification WHERE recipient_id = %s AND kind = %s ORDER BY created_at, id",
        recipient.id,
        kind,
    )


def told(desk: Desk, recipient: Actor) -> list[tuple[Any, ...]]:
    """The first accesses the recipient was told of, after a pass of the job that tells them."""
    jobs.tell_access(desk.hub.app.state.hub)
    assert desk.rows("SELECT count(*) FROM hub.support_access_due") == [(0,)]
    return kinds(desk, recipient, "support.access")


def tell_people(desk: Desk) -> int:
    """A pass of the job that tells the organizations of a change of the roster; the number told."""
    return jobs.tell_people(desk.hub.app.state.hub)


def test_a_person_gets_the_role_and_a_name(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person, "Sam")
    assert desk.rows("SELECT active, name FROM hub.support_person WHERE user_id = %s", person.id) == [(True, "Sam")]
    assert person.browser.get("/v1/support/releases").json() == {"releases": [], "truncated": False}
    assert desk.scene.writer.browser.get("/v1/support/releases").status_code == 404
    assert desk.hub.root.put(f"/v1/platform/support/{new_id()}", json={"name": "Nobody"}).status_code == 404
    assert desk.hub.root.put("/v1/platform/support/not-a-uuid", json={"name": "X"}).status_code == 404
    assert desk.hub.root.put(f"/v1/platform/support/{person.id}", json={"name": "a\nb"}).status_code == 400
    assert desk.rows("SELECT target_id FROM hub.audit WHERE action = 'support.name'") == [(person.id,)]


def test_a_role_needs_a_certification(roots: Roots, world: Any) -> None:
    person = world.user()
    refused = roots.post({"type": "role_grant", "subject": person.id, "role": "support"})
    assert refused.status_code == 409 or refused.json()["error"] == "log_rights", refused.text


def test_without_a_release_a_person_sees_nothing(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    scene = desk.scene
    assert person.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 404
    assert person.browser.get(f"/v1/orgs/{desk.org}/log").status_code == 404
    assert person.browser.get(f"/v1/scopes/{desk.wg}/events").status_code == 404
    wrapped = scene.draft.wraps(scene.admin, "wg", desk.wg, 1, [person])
    refused = scene.admin.browser.post("/v1/wraps", json={"wraps": wrapped})
    assert refused.json()["error"] == "wrap_unauthorized"
    assert desk.rows("SELECT count(*) FROM hub.key_wrap WHERE recipient_id = %s", person.id) == [(0,)]


def test_a_read_release_lets_a_person_read_and_is_noticed(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person, "Sam")
    scene = desk.scene
    response = release(desk, scene.admin, "read", [person])
    assert response.status_code == 200, response.text
    assert desk.rows("SELECT access FROM hub.support_release WHERE wg_id = %s", desk.wg) == [("read",)]
    assert kinds(desk, scene.admin, "support.release") == [("grant:read", uuid.UUID(desk.wg))]
    assert kinds(desk, person, "support.release") == [("grant:read", uuid.UUID(desk.wg))]
    listed = scene.writer.browser.get(f"/v1/orgs/{desk.org}/support").json()
    assert listed["releases"][0]["access"] == "read"
    assert listed["people"] == [{"user_id": person.id, "name": "Sam"}]
    assert scene.stranger.browser.get(f"/v1/orgs/{desk.org}/support").status_code == 404
    assert scene.writer.browser.get("/v1/orgs/not-a-uuid/support").status_code == 404
    assert scene.writer.browser.get(f"/v1/orgs/{desk.org.upper()}/support").status_code == 404
    mine = person.browser.get("/v1/support/releases").json()["releases"]
    assert [(item["org_id"], item["wg_id"], item["access"]) for item in mine] == [(desk.org, desk.wg, "read")]
    for path in (f"/v1/workgroups/{desk.wg}/tasks", f"/v1/orgs/{desk.org}/log", f"/v1/scopes/{desk.wg}/events"):
        assert person.browser.get(path).status_code == 200, path
    assert kinds(desk, scene.admin, "support.access") == []  # no request writes it
    assert told(desk, scene.admin) == told(desk, scene.admin) == [(person.id, uuid.UUID(desk.wg))]
    wraps = person.browser.get("/v1/wraps").json()["wraps"]
    assert {(item["scope_id"], item["epoch"]) for item in wraps} == {(desk.wg, 1)}
    assert person.browser.get(f"/v1/workgroups/{scene.draft.default_wg}/tasks").status_code == 404
    reads = desk.rows(
        "SELECT action, org_id FROM hub.audit WHERE actor_id = %s AND action LIKE 'read.%%' ORDER BY seq", person.id
    )
    assert ("read.workgroup.tasks", uuid.UUID(desk.org)) in reads
    task, _session = scene.start_session()
    refused = desk.prompt(person, task, scene.prompt(person, task))
    assert refused.status_code == 403, refused.text


def test_a_write_release_lets_a_person_prompt_and_write_the_whiteboard(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    scene = desk.scene
    assert release(desk, scene.writer, "read", [person]).status_code == 200
    scene.draft.add("support_grant", scene.writer, wg=desk.wg, access="write")
    assert scene.draft.post(scene.writer).status_code == 200
    task, _session = scene.start_session()
    event = scene.prompt(person, task)
    response = desk.prompt(person, task, event)
    assert response.status_code == 200, response.text
    assert desk.rows("SELECT author_id, author_kind FROM hub.event WHERE id = %s", event["header"]["id"]) == [
        (uuid.UUID(person.id), "user")
    ]
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'support.write' AND actor_id = %s", person.id) == [
        (1,)
    ]
    board = scene.post(person, scene.wg_event(person, "whiteboard.entry", ref=new_id()))
    assert board.status_code == 200, board.text
    settings = scene.post(person, scene.wg_event(person, "settings.workgroup"))
    assert settings.json()["error"] == "kind_not_allowed"
    # a support release changes no level of rules (ADR-478 section 1)
    rules = scene.post(person, scene.wg_event(person, "rules.workgroup", task="", session="", ref=""))
    assert rules.json()["error"] == "kind_not_allowed"
    created = desk.create(person)
    assert created.status_code == 403, created.text


def test_revocation_rotates_and_shuts_the_person_out(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    scene = desk.scene
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    assert revoke(desk, scene.admin, rotate=False).json()["error"] == "rotation_required"
    scene.draft.drop_pending()
    response = revoke(desk, scene.admin)
    assert response.status_code == 200, response.text
    assert desk.rows("SELECT count(*) FROM hub.support_release") == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.key_wrap WHERE recipient_id = %s", person.id) == [(0,)]
    assert person.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 404
    assert ("revoke", uuid.UUID(desk.wg)) in kinds(desk, scene.admin, "support.release")
    late = scene.draft.wraps(scene.admin, "wg", desk.wg, 2, [person])
    assert scene.admin.browser.post("/v1/wraps", json={"wraps": late}).json()["error"] == "wrap_unauthorized"


def test_catch_up_offers_every_epoch_to_the_support_persons(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    scene = desk.scene
    assert release(desk, scene.admin, "read", []).status_code == 200
    plan = scene.admin.browser.get(f"/v1/orgs/{desk.org}/catch-up").json()
    slots = [item for item in plan["missing"] if item["recipient_id"] == person.id]
    assert slots == [{"scope": "wg", "scope_id": desk.wg, "epoch": 1, "recipient_id": person.id}]


def test_a_person_leaving_support_owes_a_rotation(desk: Desk, roots: Roots, world: Any) -> None:
    leaving, staying = world.user(), world.user()
    roots.support(leaving)
    roots.support(staying)
    scene = desk.scene
    assert release(desk, scene.admin, "read", [leaving, staying]).status_code == 200
    roots.leave(leaving)
    # the append shuts the person out itself; what the organization is told waits for the job
    assert desk.rows("SELECT active FROM hub.support_person WHERE user_id = %s", leaving.id) == [(False,)]
    assert leaving.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 404
    assert desk.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", desk.org) == [([],)]
    assert kinds(desk, scene.admin, "support.people") == []
    assert (tell_people(desk), tell_people(desk)) == (1, 0)
    pending = desk.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", desk.org)[0][0]
    assert {"scope": "wg", "scope_id": desk.wg} in pending
    assert desk.rows("SELECT detail->>'change' FROM hub.audit WHERE action = 'support.people'") == [("left",)]
    assert kinds(desk, scene.admin, "support.people") == [(f"left:{leaving.id}", None)]
    assert leaving.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 404
    assert staying.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 200
    draft = scene.draft
    draft.add("rotate", scene.admin, scope="wg", scope_id=desk.wg, epoch=2)
    assert draft.post(scene.admin, draft.wraps(scene.admin, "wg", desk.wg, 2, readers(desk))).status_code == 200
    after = desk.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", desk.org)[0][0]
    assert {"scope": "wg", "scope_id": desk.wg} not in after
    # coming back: the existing row is active again, nothing is owed
    assert roots.post({"type": "role_grant", "subject": leaving.id, "role": "support"}).status_code == 200
    assert desk.rows("SELECT active FROM hub.support_person WHERE user_id = %s", leaving.id) == [(True,)]
    assert tell_people(desk) == 1
    assert (f"joined:{leaving.id}", None) in kinds(desk, scene.admin, "support.people")


def test_several_people_joining_and_leaving_in_one_batch(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One row per person and admin, in the order of the changes and the admins, however many one statement writes."""
    leaving, back, new = world.user(), world.user(), world.user()
    for person in (leaving, back):
        roots.support(person)
    scene = desk.scene
    assert release(desk, scene.admin, "read", [leaving, back]).status_code == 200
    roots.leave(back)
    assert tell_people(desk) == 1
    desk.execute("DELETE FROM hub.notification")
    response = roots.post(
        {"type": "role_revoke", "subject": leaving.id, "role": "support"},
        {"type": "role_grant", "subject": back.id, "role": "support"},
        {"type": "user_certify", "user": new.id, "pub": new.pub},
        {"type": "role_grant", "subject": new.id, "role": "support"},
    )
    assert response.status_code == 200, response.text
    people = dict(desk.rows("SELECT user_id::text, active FROM hub.support_person"))
    assert people == {leaving.id: False, back.id: True, new.id: True}
    assert tell_people(desk) == 1
    joined = [f"joined:{user}" for user in sorted([back.id, new.id])]
    assert sorted(ref for ref, _wg in kinds(desk, scene.admin, "support.people")) == [*joined, f"left:{leaving.id}"]
    org, other, first, second = uuid.UUID(new_id()), uuid.UUID(new_id()), *sorted([new_id(), new_id()])
    at, changes = desk.hub.clock(), [("joined", new.id), ("left", leaving.id)]
    monkeypatch.setattr(notify, "INSERT_ROWS", 3)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert notify.people_notices(connection, [org, other], changes, at) == []  # no admin
        for place, admin in ((org, second), (org, first), (other, second)):
            connection.execute(
                "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
                " VALUES (%s, %s, 'user', 'admin', 1)",
                (place, admin),
            )
        assert notify.people_notices(connection, [org, other], [], at) == []
        told = notify.people_notices(connection, [org, other], changes, at)
    assert [(item.org_id, str(item.recipient_id), item.ref) for item in told] == [
        (org, first, f"joined:{new.id}"),
        (org, second, f"joined:{new.id}"),
        (org, first, f"left:{leaving.id}"),
        (org, second, f"left:{leaving.id}"),
        (other, second, f"joined:{new.id}"),
        (other, second, f"left:{leaving.id}"),
    ]


def released_orgs(world: Any, count: int, readers: list[Actor]) -> list[OrgDraft]:
    """`count` organizations of their own admins, each with its default workgroup released to support."""
    drafts = [world.public_org() for _ in range(count)]
    for draft in drafts:
        admin, wg = draft.founder, draft.default_wg
        draft.add("support_grant", admin, wg=wg, access="read")
        info = draft.event(admin, "support.info", scope="wg", scope_id=wg, wg=wg)
        draft.append(admin, draft.wraps(admin, "wg", wg, 1, readers), [info])
    return sorted(drafts, key=lambda draft: draft.id)


def told_orgs(world: Any) -> list[str]:
    """The organizations whose admin was told, sorted, each as often as it was."""
    found = world.rows("SELECT org_id::text FROM hub.notification WHERE kind = 'support.people' ORDER BY org_id")
    return [org for (org,) in found]


def noticed(listener: Heard) -> list[uuid.UUID]:
    """The people whose browsers another hub process heard a notification for, sorted, each as often as it did."""
    return sorted(item.audience.id for item in listener.items() if item.frame == "notification")


def test_the_organizations_of_a_step_are_told_together(roots: Roots, world: World) -> None:
    """A step has the same number of statements however many organizations it tells, and each of them owes its own
    rotation, once."""
    leaving, staying = world.user(), world.user()
    for person in (leaving, staying):
        roots.support(person)
    drafts = released_orgs(world, 5, [leaving, staying])
    roots.leave(leaving)
    root, orgs = world.hub.config.platform_root_key, [uuid.UUID(draft.id) for draft in drafts]
    took = []
    for step in (orgs[:2], orgs[2:]):
        with world.hub.pool.connection() as connection, connection.transaction():
            ((_at, due, left, changes),) = people.waiting(connection, None)
            assert (left, changes) == (orgs if step[0] == orgs[0] else step, 1)
            counted: Any = Counted(connection)
            told = people.tell(counted, root, due, step)
        assert told == step
        took.append(counted.statements)
    assert took[0] == took[1]
    assert world.rows("SELECT count(*) FROM hub.support_people_due") == [(0,)]
    assert told_orgs(world) == [draft.id for draft in drafts]
    owed = {draft.id: [{"scope": "wg", "scope_id": draft.default_wg}] for draft in drafts}
    assert dict(world.rows("SELECT id::text, rotation_pending FROM hub.org")) == owed
    # owed already: the next change adds nothing
    assert roots.post({"type": "role_grant", "subject": leaving.id, "role": "support"}).status_code == 200
    roots.leave(leaving)
    assert jobs.tell_people(world.hub.app.state.hub) == 10
    assert dict(world.rows("SELECT id::text, rotation_pending FROM hub.org")) == owed


def test_the_logs_are_verified_before_an_organization_is_locked(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a start of the hub, which keeps no log yet: nobody waits for the verification of a whole step."""
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 3, [person])
    roots.leave(person)
    logs.ORG_LOGS.clear()
    verified = []

    def watched(*given: Any, **options: Any) -> Any:
        with world.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT 1 FROM hub.org FOR UPDATE NOWAIT")
        verified.append(given)
        return verify_log(*given, **options)

    monkeypatch.setattr("agent_hub.orgs.logs.verify_log", watched)
    assert jobs.tell_people(world.hub.app.state.hub) == 3
    assert len(verified) == 3
    assert told_orgs(world) == [draft.id for draft in drafts]


@pytest.mark.parametrize("places", [(1,), (0, 1, 2)], ids=["one", "all"])
def test_an_organization_that_is_held_is_told_alone_after_the_others(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch, places: tuple[int, ...]
) -> None:
    """A step waits for no organization another transaction holds, so it and an append that takes several never wait for
    each other in a circle. With all of them held it takes none off the row."""
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 3, [person])
    roots.leave(person)
    orgs = [uuid.UUID(draft.id) for draft in drafts]
    held, free = [orgs[place] for place in places], [org for n, org in enumerate(orgs) if n not in places]
    tell, asked = people.tell, []
    other = world.hub.pool.getconn()
    other.execute("SELECT 1 FROM hub.org WHERE id = ANY(%s) FOR UPDATE", (held,))

    def watched(connection: Any, root: bytes, due: uuid.UUID, step: list[uuid.UUID], audited: bool) -> Any:
        if step == held[:1]:  # the first one told alone: the step before it left every held one on the row
            assert connection.execute("SELECT org_ids FROM hub.support_people_due").fetchall() == [(held,)]
            other.rollback()
        answer = tell(connection, root, due, step, audited)
        asked.append((step, answer))
        return answer

    monkeypatch.setattr(people, "tell", watched)
    try:
        assert jobs.tell_people(world.hub.app.state.hub) == 3
    finally:
        other.rollback()
        world.hub.pool.putconn(other)
    assert asked == [(orgs, free), *(([org], [org]) for org in held)]
    assert told_orgs(world) == [draft.id for draft in drafts]


def test_a_step_holds_no_organization_while_it_waits_for_the_audit_lock(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the audit lock and then waits for an organization of the step, as the confirmation of an
    own agent does: the step gave its organizations back, so nobody waits in a circle, and then all are told once."""
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 3, [person])
    roots.leave(person)
    turns: list[Any] = []
    with world.hub.pool.connection() as other:
        wait_audit_lock(other)

        def turn(connection: Any) -> None:
            if not turns:
                other.execute("SELECT 1 FROM hub.org FOR UPDATE NOWAIT")
                other.commit()
            turns.append(connection)
            brief_audit_lock(connection)

        monkeypatch.setattr(jobs, "brief_audit_lock", turn)
        assert jobs.tell_people(world.hub.app.state.hub) == 3
    assert len(turns) == 1
    assert told_orgs(world) == [draft.id for draft in drafts]
    assert world.rows("SELECT count(*) FROM hub.audit WHERE action = 'support.people'") == [(3,)]


def test_a_single_organization_is_waited_for_without_the_audit_lock(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Held when the audit lock is taken first: the lock is given back before the organization is waited for."""
    person = world.user()
    roots.support(person)
    (draft,) = released_orgs(world, 1, [person])
    roots.leave(person)
    tell = people.tell
    asked: list[bool] = []
    with world.hub.pool.connection() as audit, world.hub.pool.connection() as holder:
        wait_audit_lock(audit)

        def watched(connection: Any, root: bytes, due: uuid.UUID, step: list[uuid.UUID], audited: bool) -> Any:
            if audited:
                holder.execute("SELECT 1 FROM hub.org FOR UPDATE")
            elif asked:
                try_audit_lock(holder)  # free again: it raises while another holds it
                holder.commit()
            asked.append(audited)
            return tell(connection, root, due, step, audited)

        def turn(connection: Any) -> None:
            audit.commit()
            brief_audit_lock(connection)

        monkeypatch.setattr(people, "tell", watched)
        monkeypatch.setattr(jobs, "brief_audit_lock", turn)
        assert jobs.tell_people(world.hub.app.state.hub) == 1
    assert asked == [False, True, False]
    assert told_orgs(world) == [draft.id]


def test_a_step_whose_lock_stays_held_is_left_whole_to_the_next_pass_at_once(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 2, [person])
    roots.leave(person)
    monkeypatch.setattr(jobs, "TURNS", 2)
    woken = runner.wakes(people.JOB)
    with world.hub.pool.connection() as other:
        wait_audit_lock(other)
        assert jobs.tell_people(world.hub.app.state.hub) == 0
        other.commit()
    assert runner.wakes(people.JOB) == woken + 1
    assert "2 organization(s) wait, their locks are held" in caplog.text
    assert world.rows("SELECT cardinality(org_ids) FROM hub.support_people_due") == [(2,)]
    assert jobs.tell_people(world.hub.app.state.hub) == 2
    assert told_orgs(world) == [draft.id for draft in drafts]


def test_the_notices_reach_every_hub_with_the_commit_also_when_the_process_ends_right_after_it(
    roots: Roots, world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is left to send after the commit that takes the organizations off the row."""

    class Ended(BaseException):
        """The end of the process."""

    class Ending:
        """A transaction whose process ends right after the commit that told the organizations."""

        def __init__(self, pool: Any) -> None:
            self.inner = transaction(pool)

        def __enter__(self) -> Any:
            self.connection: Any = self.inner.__enter__()
            return self.connection

        def __exit__(self, *error: Any) -> Any:
            due = self.connection.execute("SELECT 1 FROM hub.support_people_due").fetchone()
            ended = self.inner.__exit__(*error)
            if due is None:
                raise Ended
            return ended

    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 3, [person])
    roots.leave(person)
    with heard(migrated_db.writer_url) as listener:
        with monkeypatch.context() as ending:
            ending.setattr(jobs, "transaction", Ending)
            with pytest.raises(Ended):
                jobs.tell_people(world.hub.app.state.hub)
        assert noticed(listener) == sorted(uuid.UUID(draft.founder.id) for draft in drafts)
        assert jobs.tell_people(world.hub.app.state.hub) == 0
    assert told_orgs(world) == [draft.id for draft in drafts]


def test_a_count_that_cannot_be_read_leaves_the_organizations_due(
    roots: Roots, world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the unread count there is no frame: nothing is committed, and the next pass tells each once."""
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 3, [person])
    roots.leave(person)

    def broken(_connection: object, _users: object) -> dict[uuid.UUID, tuple[int, int]]:
        raise RuntimeError("the count cannot be read")

    with heard(migrated_db.writer_url) as listener:
        with monkeypatch.context() as failing:
            failing.setattr("agent_hub.push.store.counted_of", broken)
            assert jobs.tell_people(world.hub.app.state.hub) == 0
        assert (noticed(listener), told_orgs(world)) == ([], [])
        assert jobs.tell_people(world.hub.app.state.hub) == 3
        assert noticed(listener) == sorted(uuid.UUID(draft.founder.id) for draft in drafts)
    assert told_orgs(world) == [draft.id for draft in drafts]


def test_a_step_that_fails_is_halved_down_to_the_organization_that_fails(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    person = world.user()
    roots.support(person)
    drafts = released_orgs(world, 5, [person])
    roots.leave(person)
    bad = uuid.UUID(drafts[3].id)

    def broken(connection: Any, rows: list[Any]) -> None:
        if any(row.org_id == bad for row in rows):
            raise RuntimeError("the organization cannot be told")
        append_audits(connection, rows)

    with monkeypatch.context() as failing:
        failing.setattr(people, "append_audits", broken)
        assert jobs.tell_people(world.hub.app.state.hub) == 4
    failed = [line for line in caplog.messages if line.endswith("failed")]
    assert len(failed) == 1
    assert str(bad) in failed[0]
    halved = [record for record in caplog.records if record.getMessage().endswith("each half is told by itself")]
    assert [record.exc_info is not None for record in halved] == [True] * 3  # the steps of five, three and two
    assert world.rows("SELECT org_ids FROM hub.support_people_due") == [([bad],)]
    assert told_orgs(world) == [draft.id for draft in drafts if draft.id != str(bad)]
    assert jobs.tell_people(world.hub.app.state.hub) == 1
    assert told_orgs(world) == [draft.id for draft in drafts]


def pending_of(draft: OrgDraft, **params: str) -> Any:
    """What the organization's admin reads of the change it still waits for."""
    answer = draft.founder.browser.get(f"/v1/orgs/{draft.id}/support", params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()["people_pending"]


def test_an_organization_sees_that_it_waits_and_that_its_last_try_failed(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each organization by itself, also of one row: one that fails, and one that only waits since another process has
    it. Told, neither waits any more."""
    person = world.user()
    roots.support(person)
    bad, held = drafts = released_orgs(world, 2, [person])
    assert [pending_of(draft) for draft in drafts] == [None, None]
    since = format_time(world.hub.clock())
    roots.leave(person)
    assert [pending_of(draft) for draft in drafts] == [{"since": since, "failed": False}] * 2
    assert pending_of(bad, limit="2") == {"since": since, "failed": False}
    page = bad.founder.browser.get(f"/v1/orgs/{bad.id}/support", params={"part": "people"}).json()
    assert sorted(page) == ["next_before", "part", "people", "total"]
    # a later change: the oldest one that waits counts
    world.hub.clock.advance(1)
    assert roots.post({"type": "role_grant", "subject": person.id, "role": "support"}).status_code == 200

    def broken(_connection: Any, _root: bytes, _due: uuid.UUID, step: list[uuid.UUID], _audited: bool) -> None:
        if uuid.UUID(bad.id) in step:
            raise RuntimeError("the organization cannot be told")

    with monkeypatch.context() as failing:
        failing.setattr(people, "tell", broken)
        for _ in range(2):  # stored once, however often it fails
            assert jobs.tell_people(world.hub.app.state.hub) == 0
    failed = [([uuid.UUID(draft.id) for draft in drafts], [uuid.UUID(bad.id)])] * 2
    assert world.rows("SELECT org_ids, failed_ids FROM hub.support_people_due") == failed
    assert [pending_of(draft) for draft in drafts] == [
        {"since": since, "failed": True},
        {"since": since, "failed": False},
    ]
    # told of the older change alone, it is failed for the later one still
    with world.hub.pool.connection() as connection, connection.transaction():
        older, later = people.waiting(connection, None)
        root = world.hub.config.platform_root_key
        assert people.tell(connection, root, older.due, [uuid.UUID(bad.id)]) == [uuid.UUID(bad.id)]
    assert world.rows("SELECT org_ids, failed_ids FROM hub.support_people_due WHERE id = %s", older.due) == [
        ([uuid.UUID(held.id)], [])
    ]
    assert pending_of(bad) == {"since": format_time(later.at), "failed": True}
    assert jobs.tell_people(world.hub.app.state.hub) == 3
    assert [pending_of(draft) for draft in drafts] == [None, None]


def test_a_failure_that_cannot_be_stored_ends_no_pass(
    roots: Roots, world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    person = world.user()
    roots.support(person)
    first, second = released_orgs(world, 2, [person])
    roots.leave(person)
    tell = people.tell

    def broken(connection: Any, root: bytes, due: uuid.UUID, step: list[uuid.UUID], audited: bool) -> Any:
        if uuid.UUID(first.id) in step:
            raise RuntimeError("the organization cannot be told")
        return tell(connection, root, due, step, audited)

    def unstored(*_given: Any) -> None:
        raise RuntimeError("the failure cannot be stored")

    with monkeypatch.context() as failing:
        failing.setattr(people, "tell", broken)
        failing.setattr(people, "note_failed", unstored)
        assert jobs.tell_people(world.hub.app.state.hub) == 1
    assert f"organization {first.id}: its failure could not be stored" in caplog.text
    assert (pending_of(first)["failed"], pending_of(second)) == (False, None)
    # a row another process holds is not waited for, and one that no longer names the organization stays as it is
    with world.hub.pool.connection() as other, world.hub.pool.connection() as connection:
        ((due,),) = other.execute("SELECT id FROM hub.support_people_due FOR UPDATE").fetchall()
        people.note_failed(connection, due, uuid.UUID(first.id))
        other.rollback()
        people.note_failed(connection, due, uuid.UUID(second.id))
    assert world.rows("SELECT failed_ids FROM hub.support_people_due") == [([],)]


def test_a_step_is_bounded_by_its_organizations_and_its_rows(desk: Desk) -> None:
    def sizes(orgs: int, changes: int) -> list[int]:
        row = people.Waiting(desk.hub.clock(), uuid.uuid4(), [uuid.uuid4() for _ in range(orgs)], changes)
        steps = people.steps(row)
        assert [org for step in steps for org in step] == row.orgs
        return [len(step) for step in steps]

    assert sizes(120, 1) == sizes(120, 2) == [50, 50, 20]
    assert sizes(5, 40) == [2, 2, 1]
    assert sizes(2, 1000) == [1, 1]


def test_a_release_row_without_its_org_is_skipped(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    stray = new_id()
    desk.execute(
        "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
        " VALUES (%s, %s, 'read', 1, %s)",
        new_id(),
        stray,
        desk.hub.clock(),
    )
    roots.leave(person)
    assert (tell_people(desk), desk.rows("SELECT count(*) FROM hub.support_people_due")) == (1, [(0,)])
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'support.people'") == [(0,)]


def test_an_append_tells_no_organization_itself_and_wakes_the_job(
    desk: Desk, roots: Roots, world: Any, migrated_db: HubDatabase
) -> None:
    """The append stores one row however many organizations have a release and wakes the job after its commit; without a
    release there is no row and no wake. The job sends the notifications (ADR-096 section 5)."""
    person = world.user()
    before = runner.wakes(people.JOB)
    roots.support(person)
    assert desk.rows("SELECT count(*) FROM hub.support_people_due") == [(0,)]
    assert runner.wakes(people.JOB) == before
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200
    orgs = sorted([uuid.UUID(desk.org), *(uuid.UUID(new_id()) for _ in range(20))])
    for org in orgs:
        desk.execute(
            "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
            " VALUES (%s, %s, 'read', 1, %s)",
            new_id(),
            org,
            desk.hub.clock(),
        )
    roots.leave(person)
    assert runner.wakes(people.JOB) == before + 1
    due = desk.rows("SELECT joined_ids, left_ids, org_ids FROM hub.support_people_due")
    assert due == [([], [uuid.UUID(person.id)], orgs)]
    with heard(migrated_db.writer_url) as listener:
        assert tell_people(desk) == len(orgs)
        frames = [item.data["ref"] for item in listener.items() if item.frame == "notification"]
    assert frames == [f"left:{person.id}"]


def test_an_organization_that_fails_or_is_held_waits_and_the_others_are_told(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Every organization is told once: what fails is rolled back whole and told by the next pass, and a row another
    process holds is left to it."""
    (_access, job) = jobs.JOBS
    assert (job.name, job.interval_seconds, job.run, job.wakeable) == (people.JOB, 5.0, jobs.tell_people, True)
    person, scene = world.user(), desk.scene
    roots.support(person)
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    gone = uuid.UUID(new_id())
    desk.execute(
        "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
        " VALUES (%s, %s, 'read', 1, %s)",
        new_id(),
        gone,
        desk.hub.clock(),
    )
    roots.leave(person)
    root = desk.hub.app.state.hub.config.platform_root_key
    with desk.hub.pool.connection() as other, other.transaction():
        (row,) = people.waiting(other, None)
        assert people.tell(other, root, row.due, [gone]) == [gone]
        assert tell_people(desk) == 0
    # a later change, behind the page of the row that fails
    monkeypatch.setattr(people, "PAGE_ROWS", 1)
    desk.hub.clock.advance(1)
    assert roots.post({"type": "role_grant", "subject": person.id, "role": "support"}).status_code == 200

    def broken(*_args: Any) -> None:
        raise RuntimeError("the process ended before its commit")

    monkeypatch.setattr(people, "append_audits", broken)
    assert tell_people(desk) == 1  # `gone` of the later row
    assert "support.tell_people row" in caplog.text
    assert kinds(desk, scene.admin, "support.people") == []
    assert desk.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", desk.org) == [([],)]
    assert desk.rows("SELECT org_ids FROM hub.support_people_due") == [([uuid.UUID(desk.org)],)] * 2
    monkeypatch.setattr(people, "append_audits", append_audits)
    assert (tell_people(desk), tell_people(desk)) == (2, 0)
    told = [(f"left:{person.id}", None), (f"joined:{person.id}", None)]
    assert kinds(desk, scene.admin, "support.people") == told


def test_a_timed_pass_logs_what_no_wake_announced_as_a_defect(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The process that stored a change ended between its commit and its wake: whichever pass finds the row tells it and
    logs the lost event, once. A row with a wake of its own is none; the wake of another row, before or while the pass
    runs, hides nothing."""
    person = world.user()
    roots.support(person)
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200

    def stored() -> uuid.UUID:
        """A committed change without a wake, later than the ones before."""
        desk.hub.clock.advance(1)
        with desk.hub.pool.connection() as connection, connection.transaction():
            due = people.note(connection, [], [person.id], desk.hub.clock())
        assert due is not None
        return due

    def lost(due: uuid.UUID) -> str:
        return jobs.LOST % (due, 1)

    def passed() -> tuple[int, list[str]]:
        """The organizations a pass told, and the lost events it logged."""
        caplog.clear()
        told = tell_people(desk)
        return told, [line for line in caplog.messages if "a defect of the event path" in line]

    # as in a new process: nothing woke it yet
    monkeypatch.setattr(people, "WOKEN", set())
    monkeypatch.setattr(jobs, "REPORTED", set())
    first = stored()
    assert passed() == (1, [lost(first)])
    assert passed() == (0, [])
    people.wake_for(stored())
    assert passed() == (1, [])

    # the wake of a later row came before the pass
    first, second = stored(), stored()
    people.wake_for(second)
    assert passed() == (2, [lost(first)])

    # a later row is stored and woken while the pass tells the first one
    tell = people.tell
    later: list[uuid.UUID] = []

    def overlapped(*given: Any) -> Any:
        if not later:
            later.append(stored())
            people.wake_for(later[0])
        return tell(*given)

    first = stored()
    with monkeypatch.context() as meanwhile:
        meanwhile.setattr(people, "tell", overlapped)
        assert passed() == (2, [lost(first)])
    assert set(later) == people.WOKEN
    assert passed() == (0, [])
    assert not people.WOKEN
    assert not jobs.REPORTED

    def broken(*_args: Any) -> None:
        raise RuntimeError("the organization cannot be told")

    first = stored()
    with monkeypatch.context() as failing:
        failing.setattr(people, "append_audits", broken)
        assert passed() == (0, [lost(first)])
        assert passed() == (0, [])
    assert passed() == (1, [])


def test_rights_of_a_support_person(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    assert release(desk, desk.scene.admin, "write", [person]).status_code == 200
    with desk.hub.pool.connection() as connection:
        assert rights.can(connection, person.id, rights.WG_READ, wg_id=desk.wg)
        assert not rights.can(connection, person.id, rights.WG_WRITE, wg_id=desk.wg)
        assert rights.can(connection, person.id, rights.TASK_WRITE, wg_id=desk.wg, support_write=True)
        assert rights.can(connection, person.id, rights.ORG_SUPPORT, org_id=desk.org)
        assert not rights.can(connection, person.id, rights.ORG_MEMBER, org_id=desk.org)
        assert not rights.can(connection, desk.scene.writer.id, rights.ORG_SUPPORT, org_id=desk.org)
        assert store.released(connection, desk.org) == [(desk.wg, "write")]


def test_the_rights_of_many_workgroups_keep_the_support_release(desk: Desk, roots: Roots, world: Any) -> None:
    """`rights.readable_wgs` (the one read of `GET /v1/me/pr-involvement`, E-87) answers like `can(wg:read)` per
    workgroup also for a support person: the released workgroup is readable, its first access is recorded and noticed
    once, the org's other workgroup is not; and the route itself reads it."""
    person = world.user()
    roots.support(person, "Sam")
    scene = desk.scene
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    other = uuid.UUID(scene.draft.default_wg)
    wgs = [uuid.UUID(desk.wg), other, uuid.UUID(new_id())]
    with desk.hub.pool.connection() as connection, connection.transaction():
        counted: Any = Counted(connection)
        found = rights.readable_wgs(counted, uuid.UUID(person.id), wgs)
        assert counted.statements == 2  # the read and the record of the first access, however many are released
        again = rights.readable_wgs(connection, uuid.UUID(person.id), wgs)
        expected = {
            wg: org
            for wg in wgs
            if (org := rights.wg_org(connection, wg)) is not None
            and rights.can(connection, uuid.UUID(person.id), rights.WG_READ, wg_id=wg)
        }
    assert found == again == expected == {uuid.UUID(desk.wg): uuid.UUID(desk.org)}
    assert desk.rows("SELECT wg_id FROM hub.support_access WHERE user_id = %s", person.id) == [(uuid.UUID(desk.wg),)]
    assert [(ref,) for ref, _wg in told(desk, scene.admin)] == [(person.id,)]
    read = person.browser.get("/v1/me/pr-involvement", params=[("at", f"{wg}.1.{'A' * 43}") for wg in wgs])
    assert read.status_code == 200, read.text
    assert read.json()["unread"] == sorted(str(wg) for wg in wgs[1:])


class Counted:
    """A connection that counts its statements."""

    def __init__(self, connection: Any) -> None:
        self.connection, self.statements = connection, 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)

    def execute(self, *args: Any, **options: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **options)


def _also_released(desk: Desk, count: int) -> list[uuid.UUID]:
    """`count` more workgroups of the org released to support, written as the projection of the log writes them."""
    wgs = sorted(uuid.UUID(new_id()) for _ in range(count))
    for wg in wgs:
        desk.execute("INSERT INTO hub.wg SELECT %s, %s, false, 1, NULL, 1", wg, desk.org)
        desk.execute("INSERT INTO hub.support_release VALUES (%s, %s, 'read', 1, %s)", wg, desk.org, desk.hub.clock())
    return wgs


def test_the_workgroups_of_a_list_are_read_together(desk: Desk, roots: Roots, world: Any) -> None:
    """`rights.readable_holding` (`GET /v1/monitors`) answers like `can(wg:read)` per workgroup: the user's own
    workgroups, the released ones the condition names and no other; the first accesses are recorded and noticed once
    per workgroup, by a fixed number of statements."""
    person, scene = world.user(), desk.scene
    roots.support(person, "Sam")
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    *held, left_out = [uuid.UUID(desk.wg), *_also_released(desk, 4)]
    holds = f"r.wg_id <> '{left_out}'"

    def read(user: str) -> tuple[list[uuid.UUID], int]:
        with desk.hub.pool.connection() as connection, connection.transaction():
            counted: Any = Counted(connection)
            text = rights.readable_holding(counted, user, holds)
            row = connection.execute("SELECT %s::uuid[]", (text,)).fetchone()
        return sorted((row or ([],))[0]), counted.statements

    # the first call records the accesses together: the read and the record
    assert read(person.id) == (sorted(held), 2)
    assert read(person.id) == (sorted(held), 1)
    noted = desk.rows("SELECT wg_id FROM hub.support_access WHERE user_id = %s ORDER BY wg_id", person.id)
    assert noted == [(wg,) for wg in sorted(held)]
    assert sorted(told(desk, scene.admin)) == [(person.id, wg) for wg in sorted(held)]
    # a workgroup released anew is a first access again, the others are not
    desk.execute("UPDATE hub.support_release SET granted_seq = granted_seq + 1 WHERE wg_id = %s", held[1])
    assert read(person.id) == (sorted(held), 2)
    assert len(told(desk, scene.admin)) == len(held) + 1
    for user in (person, scene.reader, scene.writer, world.user()):
        everything = [wg for (wg,) in desk.rows("SELECT id FROM hub.wg")]
        with desk.hub.pool.connection() as connection, connection.transaction():
            expected = [wg for wg in everything if rights.can(connection, user.id, rights.WG_READ, wg_id=wg)]
        assert read(user.id)[0] == sorted(wg for wg in expected if wg != left_out)
    # an own access of a removed member opens nothing, and who left support reads no release
    desk.execute("UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %s", scene.reader.id)
    assert read(scene.reader.id) == ([], 1)
    roots.leave(person)
    assert read(person.id) == ([], 1)


SNAPSHOT_READS = (
    "/v1/scopes/{wg}/events",
    "/v1/tasks/{task}/operations",
    "/v1/tasks/{task}/sessions",
    "/v1/tasks/{task}/glance",
    "/v1/tasks/{task}/history",
    "/v1/tasks/{task}/people",
    "/v1/tasks/{task}/charges",
    "/v1/tasks/{task}/charges/people",
    "/v1/tasks/{task}/consumption",
    "/v1/tasks/{task}/consumption/sessions",
    "/v1/tasks/{task}/consumption/workvms",
    "/v1/tasks/{task}/ci-runs",
    "/v1/whiteboards?level=workgroup&wg={wg}&limit=10",
    "/v1/workgroups/{wg}/deploy-targets?total=true",
    "/v1/workgroups/{wg}?outdated=10",
)
"""The routes that check a right a support release gives inside one snapshot (`agent_hub.db.snapshot.read`)."""


@pytest.mark.parametrize("route", SNAPSHOT_READS)
def test_two_first_accesses_at_once_are_both_answered(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Another request of the same support person commits the first access after this request's snapshot and before its
    own record: the snapshot cannot see that row, so the record is refused as not serializable and the request reads
    once more (`agent_hub.db.snapshot`). It answers, and the first access is recorded and noticed once."""
    person, scene = world.user(), desk.scene
    roots.support(person, "Sam")
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    task, _session = scene.start_session()
    original, calls = store.note_access, []

    def overtaken(connection: Any, wgs: Any, user: Any) -> None:
        calls.append(connection.execute("SHOW transaction_isolation").fetchall()[0][0])
        if len(calls) == 1:
            with desk.hub.pool.connection() as other, other.transaction():
                original(other, wgs, user)
        original(connection, wgs, user)

    monkeypatch.setattr(store, "note_access", overtaken)
    answer = person.browser.get(route.format(wg=desk.wg, task=task))
    assert answer.status_code == 200, answer.text
    assert calls[0] == "repeatable read"
    noted = desk.rows("SELECT wg_id FROM hub.support_access WHERE user_id = %s", person.id)
    assert noted == [(uuid.UUID(desk.wg),)]
    assert told(desk, scene.admin) == [(person.id, uuid.UUID(desk.wg))]


def test_an_own_access_under_a_release_is_no_first_access(desk: Desk, roots: Roots) -> None:
    writer = desk.scene.writer
    roots.support(writer, "Sam")
    assert release(desk, desk.scene.admin, "read", [writer]).status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        text = rights.readable_holding(connection, writer.id, "true")
    assert text.count(desk.wg) == 1
    assert desk.rows("SELECT count(*) FROM hub.support_access") == [(0,)]


def test_a_support_person_lists_the_monitors_of_released_workgroups(desk: Desk, roots: Roots, world: Any) -> None:
    """Items and figures of `GET /v1/monitors` hold the released workgroups; one without a monitor counts as not
    read, so no first access of it is recorded (ADR-096 section 5)."""
    person = world.user()
    roots.support(person, "Sam")
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200
    _also_released(desk, 1)  # holds no monitor
    task = desk.scene.new_task(desk.wg)
    assert person.browser.get("/v1/monitors").json()["total"] == 0
    assert desk.rows("SELECT count(*) FROM hub.support_access WHERE user_id = %s", person.id) == [(0,)]
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour, daily_cost_cap_micro_usd,"
        " state_at, created_at, updated_at) SELECT id, org_id, wg_id, 'running', 180, 6, 10000000, %s, %s, %s"
        " FROM hub.task WHERE id = %s",
        now,
        now,
        now,
        task,
    )
    for _ in range(2):
        body = person.browser.get("/v1/monitors").json()
        assert ([item["task_id"] for item in body["monitors"]], body["total"]) == ([task], 1)
    noted = desk.rows("SELECT wg_id FROM hub.support_access WHERE user_id = %s", person.id)
    assert noted == [(uuid.UUID(desk.wg),)]
    assert told(desk, desk.scene.admin) == [(person.id, uuid.UUID(desk.wg))]


def test_a_support_person_reads_the_milestones_of_a_released_workgroup(desk: Desk, roots: Roots, world: Any) -> None:
    """The milestone, the list and the parts, for a member of the organization without an access of the workgroup: by
    the release alone, and only while the person is active."""
    person, scene = world.user(), desk.scene
    world.join(scene.draft, person)
    board = Board(scene)
    milestone, ended = (board.created(scene.writer, wg=desk.wg) for _ in range(2))
    assert board.cancel(scene.writer, ended).status_code == 200
    link = board.link()
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    assert board.add_task(scene.writer, milestone, link.task).status_code == 200
    board.item(scene.writer, milestone, desk.wg)
    parts = ("prs", "tasks", "items")

    def reads(opened: bool) -> None:
        assert board.show(person, milestone).status_code == (200 if opened else 404)
        for part in parts:
            page = board.part(person, milestone, part)
            assert (page.status_code, page.json().get("total")) == ((200, 1) if opened else (404, None)), part
        for state, listed in (("open", milestone), ("ended", ended)):
            found = board.listed(person, state=state).json()
            assert [item["id"] for item in found["items"]] == ([listed] if opened else [])
            assert (found["counts"]["live"], found["counts"]["ended"]) == ((1, 1) if opened else (0, 0))

    roots.support(person)
    reads(False)
    assert release(desk, scene.admin, "read", [person]).status_code == 200
    reads(True)
    shown = board.shown(person, milestone)
    assert ([len(shown[part]) for part in parts], shown["hidden"]) == ([1, 1, 1], {"prs": 0, "tasks": 0})
    assert told(desk, scene.admin) == [(person.id, uuid.UUID(desk.wg))]
    roots.leave(person)
    reads(False)


def test_a_first_access_recorded_by_another_call_meanwhile_is_read_anew(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two first calls of one support person at once: the later one's snapshot does not see the access the other
    recorded, so PostgreSQL refuses its record; the call answers from a new snapshot instead of failing."""
    person = world.user()
    roots.support(person, "Sam")
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200
    monkeypatch.setattr(monitor_routes, "HOLDS_SQL", "true")
    real = store.note_access
    calls: list[Any] = []

    def raced(connection: Any, wgs: Any, user: Any) -> None:
        calls.append(wgs)
        with desk.hub.pool.connection() as other, other.transaction():
            real(other, wgs, user)
        real(connection, wgs, user)

    monkeypatch.setattr(store, "note_access", raced)
    assert person.browser.get("/v1/monitors").status_code == 200
    assert len(calls) == 1
    assert len(told(desk, desk.scene.admin)) == 1


def test_the_first_accesses_are_told_in_steps_each_once(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The job `support.tell_access`: one row of many workgroups is told step by step, a pass that breaks in the middle
    is made up by the next one without telling a workgroup twice, a row that fails holds up no other row, and the
    member that released is told also when the release ended before the job came (ADR-096 section 5)."""
    (job, _people) = jobs.JOBS
    assert (job.name, job.interval_seconds, job.run) == ("support.tell_access", 5.0, jobs.tell_access)
    first, second, scene = world.user(), world.user(), desk.scene
    roots.support(first)
    roots.support(second)
    assert release(desk, scene.writer, "read", [first, second]).status_code == 200
    wgs = sorted([uuid.UUID(desk.wg), *_also_released(desk, 4)])
    for person in (first, second):
        with desk.hub.pool.connection() as connection, connection.transaction():
            store.note_access(connection, wgs, person.id)
    due = desk.rows("SELECT user_id, wg_ids FROM hub.support_access_due ORDER BY at, id")
    assert due == [(uuid.UUID(first.id), wgs), (uuid.UUID(second.id), wgs)]
    desk.execute("DELETE FROM hub.support_release WHERE wg_id = %s", desk.wg)
    monkeypatch.setattr(notify, "STEP_WORKGROUPS", 2)
    real = notify.first_access
    steps: list[Any] = []

    def broken(connection: Any, org: Any, some: Any, person: Any, at: Any) -> int:
        steps.append(person)
        written = real(connection, org, some, person, at)
        if steps == [uuid.UUID(first.id)] * 2:
            raise RuntimeError("the process ended after its write")
        return written

    monkeypatch.setattr(notify, "first_access", broken)
    jobs.tell_access(desk.hub.app.state.hub)
    assert "support.tell_access row" in caplog.text
    left = desk.rows("SELECT user_id, wg_ids FROM hub.support_access_due")
    assert left == [(uuid.UUID(first.id), wgs[2:])]
    everything = sorted((person.id, wg) for person in (first, second) for wg in wgs)
    assert sorted(told(desk, scene.admin)) == everything
    assert told(desk, scene.writer) == [(first.id, uuid.UUID(desk.wg)), (second.id, uuid.UUID(desk.wg))]
    assert jobs.tell_access(desk.hub.app.state.hub) == 0


def test_a_row_another_process_tells_is_left_to_it(desk: Desk, roots: Roots, world: Any) -> None:
    person = world.user()
    roots.support(person)
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        store.note_access(connection, [desk.wg], person.id)
    with desk.hub.pool.connection() as other, other.transaction():
        (due,) = notify.access_due(other)
        assert notify.tell_due(other, due) == 1
        assert jobs.tell_access(desk.hub.app.state.hub) == 0
    assert told(desk, desk.scene.admin) == [(person.id, uuid.UUID(desk.wg))]


def test_first_access_without_a_member_releaser(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        person, at = uuid.UUID(new_id()), desk.hub.clock()
        connection.execute("INSERT INTO hub.support_access VALUES (%s, %s, 1000000, %s)", (desk.wg, person, at))
        org, wg = uuid.UUID(desk.org), uuid.UUID(desk.wg)
        assert notify.first_access(connection, org, [wg, uuid.UUID(new_id())], person, at) == 1
        written = connection.execute(
            "SELECT id, recipient_id, org_id, wg_id, task_id, created_at FROM hub.notification WHERE ref = %s",
            (str(person),),
        ).fetchall()
        assert [row[1:] for row in written] == [
            (uuid.UUID(desk.scene.admin.id), uuid.UUID(desk.org), uuid.UUID(desk.wg), None, at)
        ]
        # the ID is a UUIDv7 of that time, as `notifications.rules.new_id` makes it
        assert is_uuid7(str(written[0][0]))
        assert written[0][0].int >> 80 == int(at.timestamp() * 1000)


def test_the_rebuild_derives_the_same_roster(desk: Desk, roots: Roots, world: Any) -> None:
    kept, left, renewed = world.user(), world.user(), world.user()
    for person in (kept, left, renewed):
        roots.support(person)
    roots.leave(left)
    assert roots.post({"type": "user_decertify", "user": renewed.id}).status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.support_person SET active = NOT active")
        assert projections.rebuild(connection) == len(roots.entries)
    assert desk.rows("SELECT user_id FROM hub.support_person WHERE active") == [(uuid.UUID(kept.id),)]


@pytest.mark.parametrize(
    ("bodies", "expected"),
    [
        ([], set()),
        ([{"type": "user_certify", "user": "a"}, {"type": "role_grant", "subject": "a", "role": "support"}], {"a"}),
        (
            [
                {"type": "user_certify", "user": "a"},
                {"type": "role_grant", "subject": "a", "role": "support"},
                {"type": "user_decertify", "user": "a"},
                {"type": "user_certify", "user": "a"},
            ],
            set(),
        ),
        (
            [
                {"type": "user_certify", "user": "a"},
                {"type": "role_grant", "subject": "a", "role": "inviter"},
                {"type": "role_grant", "subject": "a", "role": "support"},
                {"type": "role_revoke", "subject": "a", "role": "inviter"},
                {"type": "role_revoke", "subject": "a", "role": "support"},
            ],
            set(),
        ),
    ],
)
def test_roster_of_the_replayed_log(bodies: list[Json], expected: set[str]) -> None:
    assert projections.roster_of(bodies) == expected


def test_the_release_list_is_capped(desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    person = world.user()
    roots.support(person)
    assert release(desk, desk.scene.admin, "read", [person]).status_code == 200
    monkeypatch.setattr(support_routes, "RELEASES_MAX", 0)
    assert person.browser.get("/v1/support/releases").json() == {"releases": [], "truncated": True}


def test_the_releases_are_read_by_pages(desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    person = world.user()
    roots.support(person)
    releases = "/v1/support/releases"
    empty = person.browser.get(releases, params={"limit": "2"}).json()
    assert empty == {"releases": [], "truncated": False, "total": 0, "next_before": None}
    for age in (0, 0, 0, 1, 2):  # three of one time: the order of their workgroups decides
        desk.execute(
            "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
            " VALUES (%s, %s, 'read', 1, %s::timestamptz - make_interval(days => %s))",
            new_id(),
            desk.org,
            desk.hub.clock(),
            age,
        )
    whole = person.browser.get(releases).json()
    assert (len(whole["releases"]), sorted(whole)) == (5, ["releases", "truncated"])
    pages = [person.browser.get(releases, params={"limit": "2"}).json()]
    while pages[-1]["next_before"] is not None:
        params = {"limit": "2", "before": pages[-1]["next_before"]}
        pages.append(person.browser.get(releases, params=params).json())
    assert [item for page in pages for item in page["releases"]] == whole["releases"]
    assert [(len(page["releases"]), page["total"], page["truncated"]) for page in pages] == [
        (2, 5, True),
        (2, 5, True),
        (1, 5, False),
    ]
    monkeypatch.setattr(support_routes, "RELEASES_TOTAL_MAX", 3)
    assert person.browser.get(releases, params={"limit": "1"}).json()["total"] == 4  # more than 3
    # malformed, empty, and more digits or brackets than Python converts or nests
    huge = ({"limit": "9" * 4_400}, {"before": b64u_encode(b"[" * 48_000)})
    for params in ({"before": "x"}, {"limit": ""}, {"before": ""}, *huge):
        refused = person.browser.get(releases, params=params, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert desk.scene.writer.browser.get(releases, params={"limit": "2"}).status_code == 404


def test_a_reader_member_that_is_support_writes_under_the_release(desk: Desk, roots: Roots) -> None:
    """ADR-096 §4: a member with read access that is also support prompts under a write release (either right
    suffices); the write is audited as support's."""
    scene = desk.scene
    roots.support(scene.reader)
    assert release(desk, scene.admin, "write", [scene.reader]).status_code == 200
    task, _session = scene.start_session()
    response = desk.prompt(scene.reader, task, scene.prompt(scene.reader, task))
    assert response.status_code == 200, response.text
    assert desk.rows(
        "SELECT count(*) FROM hub.audit WHERE action = 'support.write' AND actor_id = %s", scene.reader.id
    ) == [(1,)]
    # a member's own write stays a member's write
    own = desk.prompt(scene.writer, task, scene.prompt(scene.writer, task))
    assert own.status_code == 200, own.text
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'support.write'") == [(1,)]


def test_the_todos_of_a_task_are_for_members_only(desk: Desk, roots: Roots, world: Any) -> None:
    """pull-request-records.md ("The Agent API"; `agent_hub.records.routes._member_task`): a support person whom a
    write release lets read the task and prompt it neither lists, adds, marks done nor drops its to-dos, nor lists the
    to-dos of a pull request: each is `404 not_found`, as for a task it cannot read, and leaves no first access of the
    release behind. The members of the workgroup read and write them as before."""
    person = world.user()
    roots.support(person)
    scene = desk.scene
    assert release(desk, scene.admin, "write", [person]).status_code == 200
    task, _session = scene.start_session()
    todos = f"/v1/tasks/{task}/todos"
    added = scene.writer.browser.post(todos, json={"todo_id": new_id()})
    assert added.status_code == 200, added.text
    todo = added.json()["todo"]["id"]
    assert scene.reader.browser.get(todos).status_code == 200
    done = {"repo": "example-org/example-repo", "number": 1, "head_sha": "a" * 40}
    refused = [
        person.browser.get(todos),
        person.browser.post(todos, json={"todo_id": new_id()}),
        person.browser.post(f"{todos}/{todo}/done", json=done),
        person.browser.post(f"{todos}/{todo}/drop", json={}),
        person.browser.get(f"/v1/orgs/{desk.org}/pulls/example-org/example-repo/1/todos"),
    ]
    assert [(response.status_code, response.json()["error"]) for response in refused] == [(404, "not_found")] * 5
    assert desk.rows("SELECT count(*) FROM hub.support_access WHERE user_id = %s", person.id) == [(0,)]
    assert desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task) == [(1,)]
    # the release itself still lets the person read the task's workgroup
    assert person.browser.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 200


def test_the_support_of_an_organization_is_read_by_pages(
    desk: Desk, roots: Roots, world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, path = desk.scene.writer.browser, f"/v1/orgs/{desk.org}/support"
    empty = {"releases": [], "releases_total": 0, "people": [], "people_total": 0, "people_pending": None}
    assert reader.get(path, params={"limit": "2"}).json() == empty
    for name in ("cy", "Ann", "Bo", "Ann", "nameless"):
        roots.support(world.user(), name)
    desk.execute("UPDATE hub.support_person SET name = NULL WHERE name = 'nameless'")
    for age in (3, 0, 2, 0, 1):  # two of one time: the order of their workgroups decides
        desk.execute(
            "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
            " VALUES (%s, %s, 'read', 1, %s::timestamptz - make_interval(days => %s))",
            new_id(),
            desk.org,
            desk.hub.clock(),
            age,
        )
    whole = reader.get(path).json()
    assert (len(whole["releases"]), len(whole["people"])) == (5, 5)
    assert sorted(whole) == ["people", "people_pending", "releases"]
    # the whole lists stay in the order of their IDs; a page has the latest grant first and the people by name
    releases = sorted(whole["releases"], key=lambda row: str(row["granted_at"]), reverse=True)
    people = sorted(whole["people"], key=lambda row: (row["name"] is None, str(row["name"]).lower()))
    assert [row["name"] for row in people] == ["Ann", "Ann", "Bo", "cy", None]
    assert reader.get(path, params={"limit": "2"}).json() == {
        "releases": releases[:2],
        "releases_total": 5,
        "people": people[:2],
        "people_total": 5,
        "people_pending": None,
    }
    for limit in (1, 2, 5):
        assert walk(reader, path, "releases", limit=limit, part="releases") == (releases, {5})
        assert walk(reader, path, "people", limit=limit, part="people") == (people, {5})
    one = reader.get(path, params={"part": "releases", "wg": releases[3]["wg_id"]}).json()
    assert (one["releases"], one["total"], one["next_before"]) == ([releases[3]], 1, None)
    assert reader.get(path, params={"part": "releases", "wg": new_id()}).json()["total"] == 0
    monkeypatch.setattr(support_routes, "RELEASES_TOTAL_MAX", 3)
    assert reader.get(path, params={"limit": "1"}).json()["releases_total"] == 4  # more than 3
    assert refused(reader, path, part="nobody") == ["/part"]
    assert refused(reader, path, before="x") == ["/before"]
    assert refused(reader, path, part="people", before="x") == ["/before"]
    assert refused(reader, path, part="releases", wg="x") == ["/wg"]
    for params in ({"wg": new_id()}, {"wg": new_id(), "part": "people"}, {"wg": new_id(), "limit": "2"}):
        assert refused(reader, path, **params) == ["/wg"]
    assert desk.scene.stranger.browser.get(path, params={"limit": "2"}).status_code == 404
