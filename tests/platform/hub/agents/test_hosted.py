"""U-HUB-agents (the hosted orchestrator, ADR-320, ADR-763; 11-agent-access.md section 11a): `POST /v1/tasks` with
`orchestrator: true` creates the user's one hosted orchestrator in the user's private organization with the built-in
profile `orchestrator` (audit `task.create` with `orchestrator`); a second one is refused (`orchestrator_unavailable`,
`exists`), also when the first one is closed and under concurrent creations; a creation takes the user's pairing lock
before the audit lock, so it never closes a cycle with an orchestrator registration; `GET /v1/me/orchestrator` always
names the same one, with its task, newest main session and that session's agent (with its last use), also when its
task is closed, and closing it keeps it the user's one (a prompt reopens it); the database holds one row per user
(migration 0097_hosted_orchestrator_one_per_user, `mark` answers a second one with `exists`); a user with a second one
of the rollout keeps both and sees one; the profile never changes; the confirmation of its session pairing needs no
pairing-tagged login (the browser session of the person suffices), every other pairing still does; a suspend keeps its
orchestrator, stopped still revokes it. Attacks: another organization, an agent of the user, another user."""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.agents import hosted, orchestrator, store
from agent_hub.agents.scope import ORCHESTRATOR_EXCEPTIONS, agent_allowed
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.http.context import HubContext
from agent_hub.orgs import routes as org_routes
from agent_hub.orgs.append import trust_entry
from agent_hub.profiles import store as profiles_store
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR, ORCHESTRATOR_OPERATIONS, Profile
from agent_hub.scheduler import load
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import apply
from agent_hub.stream.publish import CLOSE_KEYS
from agent_hub.tasks import completion, service
from tests.platform.hub.agents.own import confirm_body, submitted
from tests.platform.hub.agents.support import agent_row, rows
from tests.platform.hub.agents.test_orchestrator import (
    Scene,
    audits,
    build,
    execute,
    hand_over,
    insert_session,
    orchestrator_of,
    refused,
    register,
    transition,
)
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id

NOT_CONTRACT = {"contract": False}
STEP_CONFIRMATION_OFF = Switches(features.LOCAL, frozenset(features.FEATURES) - {features.STEP_CONFIRMATION})
"""Every feature on but `step_confirmation`: for the tests of the built refusal of a step of the person (ADR-1528
section 3); with the switch on, `hub/stepconfirm/test_step_confirmation.py` holds the confirmation."""


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


def body(draft: OrgDraft, actor: Actor, task: str | None = None, **extra: Any) -> dict[str, Any]:
    task_id = task or new_id()
    wg = draft.default_wg
    meta = draft.event(actor, "task.meta", scope="wg", scope_id=wg, wg=wg, task=task_id)
    prompt = draft.event(actor, "prompt", scope="wg", scope_id=wg, wg=wg, task=task_id)
    return {"task_id": task_id, "wg_id": wg, "events": [meta, prompt], "orchestrator": True, **extra}


def create(actor: Actor, sent: dict[str, Any], **options: Any) -> Any:
    return actor.browser.post("/v1/tasks", json=sent, **options)


def created(world: World, user: Actor, draft: OrgDraft) -> str:
    """The user's hosted orchestrator, created through the route; its task."""
    item = body(draft, user)
    response = create(user, item)
    assert response.status_code == 200, response.text
    world.hub.clock.advance(1)
    return str(item["task_id"])


def earlier(world: World, user: Actor, draft: OrgDraft, number: int) -> str:
    """A hosted orchestrator of `user` as the hub of ADR-432 section 7 stored it before ADR-763 (a plain task of the
    private organization with its row); its task."""
    task, _session = insert_session(world.hub, draft, user, None)
    execute(
        world.hub,
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, %s)",
        task,
        user.id,
        world.hub.clock(),
        number,
    )
    world.hub.clock.advance(1)
    return task


def rollout(world: World, user: Actor, draft: OrgDraft, device: Actor | None = None) -> tuple[str, str]:
    """One more hosted orchestrator of `user` as the hub code before 0088_hosted_orchestrator_tasks stored it during a
    rollout: only the table of 0053 names it (`hosted_rows`). `hub.hosted_orchestrator_task` holds at most one row per
    user (0097_hosted_orchestrator_one_per_user), so this is the only way a user has two. Its task and session."""
    task, session = insert_session(world.hub, draft, user, device)
    execute(
        world.hub,
        "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (user_id) DO UPDATE SET task_id = EXCLUDED.task_id, created_at = EXCLUDED.created_at",
        user.id,
        task,
        world.hub.clock(),
    )
    world.hub.clock.advance(1)
    return task, session


def me(actor: Actor) -> dict[str, Any]:
    response = actor.browser.get("/v1/me/orchestrator")
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_hosted_orchestrator_is_created_in_the_private_organization(world: World) -> None:
    user = world.user()
    draft = world.private_org(user)
    assert me(user) == {"orchestrator": None, "orchestrators": []}
    sent = body(draft, user)
    response = create(user, sent)
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["agent_profile"] == BUILTIN[ORCHESTRATOR].as_json()
    assert task["agent_profile"]["operations"] == sorted(ORCHESTRATOR_OPERATIONS)  # ADR-912, ADR-2807
    assert rows(world.hub, "SELECT user_id::text, task_id::text FROM hub.hosted_orchestrator") == [
        (user.id, sent["task_id"])
    ]
    [detail] = rows(world.hub, "SELECT detail FROM hub.audit WHERE action = 'task.create'")
    initial = {"urgency": "normal", "assignee_id": None, "topic_id": None}
    assert detail == ({"origin": "browser", "orchestrator": True, **initial},)
    found = me(user)["orchestrator"]
    session = response.json()["session"]
    assert found["task_id"] == sent["task_id"]
    assert (found["org_id"], found["wg_id"]) == (draft.id, draft.default_wg)
    assert found["session"]["session_id"] == session["session_id"]
    assert found["agent"] is None
    assert rows(world.hub, "SELECT count(*) > 0 FROM hub.audit WHERE action = 'read.me.orchestrator'") == [(True,)]
    # the same request again is a repetition; the same events without the flag are another request
    again = create(user, sent)
    assert again.json()["replayed"] is True
    plain = {key: value for key, value in sent.items() if key != "orchestrator"}
    refused(create(user, plain), 409, "id_conflict")
    assert me(user)["orchestrators"] == [found]


@pytest.mark.parametrize("named", [{}, {"early_compaction": False}], ids=["unnamed", "off"])
def test_the_hosted_orchestrator_never_compacts_early(world: World, fleet: Fleet, named: dict[str, Any]) -> None:
    """ADR-5798: switching the earlier compaction on for it is refused; the choice is stored for its subagents, and its
    own session's entry of the device state names no number."""
    user = world.user()
    draft = world.private_org(user)
    device = world.device("platform")
    on = body(draft, user, early_compaction=True)
    refused(create(user, on), 403, "forbidden", "orchestrator")
    assert rows(world.hub, "SELECT count(*) FROM hub.task WHERE id = %s", on["task_id"]) == [(0,)]
    response = create(user, body(draft, user, **named))
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == {
        "chosen": not named,
        "early": False,
        "tokens": None,
        "reason": "hosted",
    }
    session = response.json()["session"]["session_id"]
    world.join(draft, device, wgs={draft.default_wg: "device"})
    execute(world.hub, "UPDATE hub.session SET device_id = %s WHERE id = %s", device.id, session)
    state = fleet.client(device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    [entry] = [item for item in state.json()["sessions"] if item["session_id"] == session]
    assert "compact_tokens" not in entry


def test_a_second_hosted_orchestrator_is_refused(world: World) -> None:
    """ADR-763: exactly one per user. A second creation is `409 orchestrator_unavailable` (`exists`) and stores
    nothing; `GET /v1/me/orchestrator` names the same one every time; another user has their own."""
    user = world.user()
    draft = world.private_org(user)
    first = created(world, user, draft)
    second = body(draft, user)
    refused(create(user, second), 409, "orchestrator_unavailable", hosted.EXISTS)
    assert rows(world.hub, "SELECT count(*) FROM hub.task WHERE id = %s", second["task_id"]) == [(0,)]
    assert rows(world.hub, "SELECT count(*) FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [(1,)]
    # the table of 0053 names it for the previous hub code
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator WHERE user_id = %s", user.id) == [
        (first,)
    ]
    listed = me(user)
    assert (listed["orchestrator"]["task_id"], listed["orchestrator"]["number"]) == (first, 1)
    assert listed["orchestrators"] == [listed["orchestrator"]]
    assert me(user)["orchestrator"]["task_id"] == first  # always the same one
    # another user creates their own, and theirs alone
    other = world.user()
    other_draft = world.private_org(other)
    theirs = created(world, other, other_draft)
    assert me(other)["orchestrator"]["task_id"] == theirs
    refused(create(other, body(other_draft, other)), 409, "orchestrator_unavailable", hosted.EXISTS)


def test_closing_keeps_the_same_one_and_a_prompt_reopens_it(world: World) -> None:
    """ADR-763 section 5: closing its task ends its session; the task stays the user's hosted orchestrator (named with
    phase `closed`, resumable), a creation is still refused, and the page's prompt reopens the same task."""
    user = world.user()
    draft = world.private_org(user)
    first = created(world, user, draft)
    assert user.browser.post(f"/v1/tasks/{first}/close", json={}).status_code == 200
    closed = me(user)
    assert closed["orchestrators"] == []
    found = closed["orchestrator"]
    assert (found["task_id"], found["task_state"]) == (first, "closed")
    assert (found["status"]["phase"], found["status"]["resumable"]) == ("closed", True)
    refused(create(user, body(draft, user)), 409, "orchestrator_unavailable", hosted.EXISTS)
    wg = draft.default_wg
    event = draft.event(user, "prompt", scope="wg", scope_id=wg, wg=wg, task=first)
    sent = user.browser.post(f"/v1/tasks/{first}/prompts", json={"event": event})
    assert sent.status_code == 200, sent.text
    reopened = me(user)
    assert reopened["orchestrator"]["task_id"] == first
    assert reopened["orchestrator"]["task_state"] != "closed"
    assert reopened["orchestrators"] == [reopened["orchestrator"]]


def test_concurrent_creations_yield_one(world: World) -> None:
    """ADR-763 section 2: two creations of one user that wait at the same time for the user's lock - exactly one
    commits, the other one is refused with `exists`."""
    user = world.user()
    draft = world.private_org(user)
    context: HubContext = world.hub.app.state.hub
    sent = [body(draft, user) for _ in range(2)]
    outcomes: list[str] = []

    def attempt(item: dict[str, Any]) -> None:
        try:
            service.create_task(
                context,
                uuid.UUID(user.id),
                uuid.UUID(item["task_id"]),
                uuid.UUID(item["wg_id"]),
                item["events"],
                orchestrator=True,
            ).announce()
            outcomes.append("created")
        except HubError as error:
            outcomes.append(f"{error.code}:{(error.detail or {}).get('reason')}")

    with world.hub.pool.connection() as connection, connection.transaction():
        store.lock_user(connection, uuid.UUID(user.id))  # both creations reach the lock while it is held
        threads = [threading.Thread(target=attempt, args=(item,)) for item in sent]
        for thread in threads:
            thread.start()
        # released once both wait for it (`lock_waits`), not after a fixed sleep that made each wait a hub statement
        # over the budget
        until_waiting(world.hub.pool, 2, what="the two creations")
        assert outcomes == []  # both wait for the lock
    for thread in threads:
        thread.join(20)
    assert sorted(outcomes) == ["created", f"orchestrator_unavailable:{hosted.EXISTS}"], outcomes
    assert rows(world.hub, "SELECT count(*) FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [(1,)]
    (stored,) = rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id)
    assert me(user)["orchestrator"]["task_id"] == stored[0]


_AUDIT_LOCK_TRIED = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"


def test_a_creation_waits_for_the_pairing_lock_holding_no_audit_lock(world: World) -> None:
    """The lock order of the pairing lock (`store.lock_user`): before `append_events` and the global audit lock. An
    orchestrator registration of the user (`orchestrator.register`) holds the user's pairing lock and then appends its
    audit row under the audit lock; a creation of the user's hosted orchestrator took the audit lock in
    `append_events` and the pairing lock only in `hosted.check_new`, so the two waited for each other. Now the
    creation takes the pairing lock first (`hosted.lock_new`): while the registration holds it, the creation waits
    holding no audit lock, the registration appends its audit row at once and commits, and the creation follows."""
    user = world.user()
    draft = world.private_org(user)
    context: HubContext = world.hub.app.state.hub
    item = body(draft, user)
    outcomes: list[str] = []

    def creation() -> None:
        try:
            service.create_task(
                context,
                uuid.UUID(user.id),
                uuid.UUID(item["task_id"]),
                uuid.UUID(item["wg_id"]),
                item["events"],
                orchestrator=True,
            ).announce()
            outcomes.append("created")
        except (HubError, psycopg.Error) as error:
            outcomes.append(repr(error))

    thread = threading.Thread(target=creation)
    with world.hub.pool.connection() as registration, registration.transaction():
        registration.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails, it never hangs
        store.lock_user(registration, uuid.UUID(user.id))  # `register`: the pairing lock, then its audit row
        thread.start()
        until_waiting(world.hub.pool, 1, what="the creation")
        # the creation waits for the pairing lock and holds no audit lock meanwhile: the registration takes it at once
        tried = registration.execute(_AUDIT_LOCK_TRIED, (AUDIT_LOCK,)).fetchone()
        assert tried == (True,), "the creation holds the audit lock while it waits for the pairing lock"
        append_audit(
            registration,
            AuditRow(
                at=world.hub.clock(),
                actor_kind="user",
                actor_id=uuid.UUID(user.id),
                action="agent.pairing",
                result="ok",
                target_kind="agent",
                target_id=new_id(),
            ),
        )
    thread.join(20)
    assert outcomes == ["created"], outcomes
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [
        (item["task_id"],)
    ]


def test_the_database_holds_one_row_per_user(world: World) -> None:
    """Migration 0097_hosted_orchestrator_one_per_user: the unique index on `user_id` refuses a second row of a user,
    whatever writes it, and `mark` - also without `check_new` before it - answers it with `409 orchestrator_unavailable`
    (`exists`) and writes nothing, in neither table; another user's first one is recorded as before."""
    user = world.user()
    draft = world.private_org(user)
    first = created(world, user, draft)
    second, _session = insert_session(world.hub, draft, user, None)
    with (
        world.hub.pool.connection() as connection,
        connection.transaction(),
        pytest.raises(HubError) as refused_mark,
    ):
        hosted.mark(connection, uuid.UUID(user.id), uuid.UUID(second), world.hub.clock())
    assert (refused_mark.value.code, refused_mark.value.detail) == (
        "orchestrator_unavailable",
        {"reason": hosted.EXISTS},
    )
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [
        (first,)
    ]
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator WHERE user_id = %s", user.id) == [
        (first,)
    ]
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(
            world.hub,
            "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 2)",
            second,
            user.id,
            world.hub.clock(),
        )
    other = world.user()
    theirs, _session = insert_session(world.hub, world.private_org(other), other, None)
    with world.hub.pool.connection() as connection, connection.transaction():
        hosted.mark(connection, uuid.UUID(other.id), uuid.UUID(theirs), world.hub.clock())
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s", other.id) == [
        (theirs,)
    ]


def test_a_user_with_a_second_one_of_the_rollout_keeps_both_and_sees_one(world: World) -> None:
    """ADR-763 section 4: a user has two only when the second one is a row of the rollout that the table of 0053 alone
    names (`hub.hosted_orchestrator_task` holds one per user); nothing is closed or deleted, the hub names the newest
    whose task is not closed, else the newest, and refuses one more."""
    user = world.user()
    draft = world.private_org(user)
    older = earlier(world, user, draft, 1)
    newer, _session = rollout(world, user, draft)
    assert me(user)["orchestrator"]["task_id"] == newer
    assert [entry["task_id"] for entry in me(user)["orchestrators"]] == [newer]
    refused(create(user, body(draft, user)), 409, "orchestrator_unavailable", hosted.EXISTS)
    assert user.browser.post(f"/v1/tasks/{newer}/close", json={}).status_code == 200
    assert me(user)["orchestrator"]["task_id"] == older  # the newest open one
    assert user.browser.post(f"/v1/tasks/{older}/close", json={}).status_code == 200
    every = me(user)
    assert (every["orchestrator"]["task_id"], every["orchestrators"]) == (newer, [])  # all closed: the newest
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [
        (older,)
    ]


def test_a_hosted_orchestrator_of_the_previous_hub_code_counts(world: World) -> None:
    """Migration 0088_hosted_orchestrator_tasks is additive: a hosted orchestrator the previous hub code created during
    the rollout is only in the table of 0053. It is named (with the number 1), its profile stays fixed, and it counts:
    a creation is refused."""
    user = world.user()
    draft = world.private_org(user)
    first = created(world, user, draft)
    # as the previous hub code wrote it: only the table of 0053 names it
    execute(world.hub, "DELETE FROM hub.hosted_orchestrator_task WHERE task_id = %s", first)
    found = me(user)["orchestrator"]
    assert (found["task_id"], found["number"]) == (first, 1)
    response = user.browser.put(f"/v1/tasks/{first}/agent-profile", json={"profile": "development"})
    refused(response, 403, "forbidden", "orchestrator")
    refused(create(user, body(draft, user)), 409, "orchestrator_unavailable", hosted.EXISTS)


def test_only_in_the_users_own_private_organization(world: World) -> None:
    user = world.user()
    public = world.public_org(user)
    refused(create(user, body(public, user)), 409, "orchestrator_unavailable", "not_private")
    other = world.user()
    foreign = world.private_org(other)
    # another user's private organization: the workgroup is not writable for this user
    assert create(user, body(foreign, user)).status_code in (403, 404)
    assert rows(world.hub, "SELECT count(*) FROM hub.hosted_orchestrator") == [(0,)]


def test_never_captured_and_never_an_analysis(world: World) -> None:
    user = world.user()
    draft = world.private_org(user)
    captured = body(draft, user)
    captured["events"] = captured["events"][:1]
    response = create(user, captured)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/orchestrator"]})
    analysed = body(draft, user, analysis={"scope": "org"})
    response = create(user, analysed)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/orchestrator"]})
    wrong = create(user, body(draft, user, orchestrator="yes"), extensions=NOT_CONTRACT)
    assert wrong.status_code == 400


def test_the_profile_of_the_hosted_orchestrator_never_changes(world: World) -> None:
    user = world.user()
    draft = world.private_org(user)
    sent = body(draft, user)
    assert create(user, sent).status_code == 200
    for profile in ("development", None):
        response = user.browser.put(f"/v1/tasks/{sent['task_id']}/agent-profile", json={"profile": profile})
        refused(response, 403, "forbidden", "orchestrator")
    with world.hub.pool.connection() as connection:
        child = profiles_store.for_task(connection, sent["task_id"], BUILTIN["read_only"])
        assert (child.name, child.operations) == (ORCHESTRATOR, BUILTIN["read_only"].operations)
        plain = Profile("review", frozenset({"github.get_checks"}), "all")
        task = new_id()
        execute(
            world.hub,
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, 'idle', created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            task,
            sent["task_id"],
        )
        assert profiles_store.for_task(connection, task, plain) == plain


# --- approval and lifetime of its session -----------------------------------------------------------------------------


def hosted_scene(world: World, fleet: Fleet) -> Scene:
    scene = build(world, fleet)
    now = world.hub.clock()
    execute(
        world.hub,
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        scene.task,
        scene.user.id,
        now,
    )
    # the snapshot a hosted orchestrator's task gets at its creation (`tasks.service._profile_snapshot`)
    execute(
        world.hub,
        "UPDATE hub.task SET agent_profile = %s WHERE id = %s",
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
        scene.task,
    )
    return scene


def test_the_hosted_session_is_confirmed_by_the_browser_session_without_a_gesture(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    agent = register(scene)
    confirmed = confirm_body(scene.hub, agent, scene.user, [scene.draft], gen=1)
    response = scene.user.browser.post("/v1/me/agents", json=confirmed.body)
    assert response.status_code == 200, response.text
    submitted(scene.draft)
    # confirmed, not claimed yet: never used
    waiting = me(scene.user)["orchestrator"]["agent"]
    assert waiting == {"agent_id": str(agent.agent_id), "state": "confirmed", "last_used_at": None}
    hand_over(scene, agent, confirmed.secret)
    claimed = agent.client(scene.hub).post("/v1/agent/claim", json=confirmed.claim_body)
    assert claimed.status_code == 200, claimed.text
    found = me(scene.user)["orchestrator"]
    assert found["session"]["session_id"] == scene.session
    used = format_time(world.hub.clock())
    assert found["agent"] == {"agent_id": str(agent.agent_id), "state": "active", "last_used_at": used}
    # every other pairing still needs the pairing-tagged login
    plain = build(world, fleet)
    other = register(plain)
    sent = confirm_body(plain.hub, other, plain.user, [plain.draft], gen=1)
    refused(plain.user.browser.post("/v1/me/agents", json=sent.body), 403, "pairing_gesture_required")
    with world.hub.pool.connection() as connection:
        assert hosted.skip_gesture(connection, uuid.UUID(scene.user.id), agent.agent_id)
        assert not hosted.skip_gesture(connection, uuid.UUID(plain.user.id), agent.agent_id)
        assert not hosted.skip_gesture(connection, uuid.UUID(plain.user.id), other.agent_id)


def _person_stopped(scene: Scene) -> None:
    """The owner stopped the scene's session (the audit row `session.control` `stop`, `failover.held`)."""
    with scene.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=scene.hub.clock(),
                actor_kind="user",
                actor_id=uuid.UUID(scene.user.id),
                action="session.control",
                result="ok",
                session_id=uuid.UUID(scene.session),
                task_id=uuid.UUID(scene.task),
                org_id=uuid.UUID(scene.draft.id),
                wg_id=uuid.UUID(scene.draft.default_wg),
                detail={"action": "stop"},
            ),
        )


def _next_main(scene: Scene, device: Actor | None = None, state: str = "vm_ready") -> Scene:
    """The next main session of the scene's task (as the monitor sweep places it), on `device` (default the same)."""
    scene.hub.clock.advance(1)
    on = device or scene.device
    _task, session = insert_session(scene.hub, scene.draft, scene.user, on, state=state, task=scene.task)
    return replace(scene, session=session, device=on)


def _takeovers(scene: Scene) -> list[tuple[str, dict[str, Any]]]:
    return [(str(row[2]), row[5]) for row in audits(scene, "agent.takeover")]


def _withdrawn(scene: Scene) -> list[str]:
    """The pairings of the scene's session its device is told to delete (`pending`, step `revoked`)."""
    with scene.hub.pool.connection() as connection:
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), scene.hub.clock())
    return [item["pairing_id"] for item in work if (item["session_id"], item["step"]) == (scene.session, "revoked")]


def test_a_suspend_keeps_the_hosted_orchestrator_and_its_own_end_parks_it(world: World, fleet: Fleet) -> None:
    """ADR-320 section 4 and the owner's decision of 2026-12-22 (ADR-940 section 7): a suspend keeps the hosted
    orchestrator; an end by itself (`stopped`, `failed`) parks it - still `active`, its claim `missing`, so no session
    serves it - for the next main session of the task."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "idle")
    transition(scene, "suspended")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert row["state"] == "active"
    assert agent.client(scene.hub).get("/v1/agent/me").status_code == 200
    transition(scene, "resuming")
    transition(scene, "working")
    assert me(scene.user)["orchestrator"]["agent"]["state"] == "active"
    transition(scene, "stopping")
    transition(scene, "stopped")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("active", None, "missing")
    assert _takeovers(scene) == [(str(agent.agent_id), {"agent": str(agent.agent_id), "step": "parked"})]
    status = me(scene.user)["orchestrator"]["status"]
    assert status["phase"] == "ended"  # the page offers its resume as before
    # a late `claimed` report of the ended session (still in its device's outbox) changes nothing: the parked agent
    # stays in the takeover and under its bound
    late = orchestrator.ClaimReport(
        uuid.UUID(scene.session), agent.agent_id, "claimed", True, None, world.hub.clock() + timedelta(seconds=5)
    )
    with world.hub.pool.connection() as connection, connection.transaction():
        assert orchestrator.report_claim(connection, uuid.UUID(scene.device.id), late, world.hub.clock()) is None
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["vm_claim"]) == ("active", "missing")
    world.hub.clock.advance(orchestrator.TAKEOVER_BOUND_SECONDS + 1)
    with world.hub.pool.connection() as connection, connection.transaction():
        assert orchestrator.expire_restores(connection, world.hub.clock()) == [
            (uuid.UUID(scene.user.id), agent.agent_id)
        ]


def test_a_lost_claim_waits_for_the_audit_lock_holding_no_row_of_the_agent(world: World, fleet: Fleet) -> None:
    """The lock order of `agents.fullaccess`: the audit lock, then the agent's row. An act of the agent holds the audit
    lock when it asks for the row, so a report that revokes the agent takes the audit lock first as well: while
    another transaction holds it, the report waits without a lock on the row, and that transaction reads the row at
    once."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    device, now = uuid.UUID(scene.device.id), world.hub.clock()
    report = orchestrator.ClaimReport(uuid.UUID(scene.session), agent.agent_id, orchestrator.MISSING, False, None, now)
    outcomes: list[object] = []

    def reporting() -> None:
        try:
            with world.hub.pool.connection() as connection, connection.transaction():
                outcomes.append(orchestrator.report_claim(connection, device, report, now))
        except (HubError, psycopg.Error) as error:
            outcomes.append(repr(error))

    thread = threading.Thread(target=reporting)
    with world.hub.pool.connection() as acting, acting.transaction():
        acting.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails, it never hangs
        acting.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        thread.start()
        until_waiting(world.hub.pool, 1, what="the report")
        held = acting.execute("SELECT state FROM hub.agent WHERE id = %s FOR SHARE NOWAIT", (agent.agent_id,))
        assert held.fetchone() == ("active",)
    thread.join(20)
    assert outcomes == [(uuid.UUID(scene.user.id), agent.agent_id)], outcomes
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"], row["vm_claim"]) == ("revoked", "session_ended", "lost")


def test_the_next_main_session_on_the_same_device_takes_over_the_parked_orchestrator(
    world: World, fleet: Fleet
) -> None:
    """Task #1635 on Telegram: the monitor sweep's new main session of the same task runs on the device that keeps the
    parked state; at its first `working` it takes the orchestrator over without a new browser approval - the agent is
    bound to it with its claim `missing`, so the device is ordered the restore (`restore`), no new keys are asked, and
    the status says `connecting` (`claim_missing`) until the device reports the claim."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    ended = scene.session
    transition(scene, "stopped")
    nxt = _next_main(scene)
    with world.hub.pool.connection() as connection:
        assert orchestrator.pending(connection, uuid.UUID(scene.device.id), world.hub.clock()) == []
    transition(nxt, "working")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], str(row["session_id"]), row["vm_claim"]) == ("active", nxt.session, "missing")
    with world.hub.pool.connection() as connection:
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), world.hub.clock())
        assert hosted.connected(connection, uuid.UUID(nxt.session), uuid.UUID(scene.user.id)) is False
    assert work == [{"session_id": nxt.session, "step": "restore", "pairing_id": str(agent.agent_id)}]
    status = me(scene.user)["orchestrator"]
    assert status["session"]["session_id"] == nxt.session
    assert (status["status"]["phase"], status["status"]["reason"]) == ("connecting", "claim_missing")
    taken = {"agent": str(agent.agent_id), "step": "taken", "from_session": ended}
    assert _takeovers(scene)[-1] == (str(agent.agent_id), taken)
    assert agent.client(scene.hub).get("/v1/agent/me").status_code == 200
    # the device restores it and reports the claim: it runs, and the notices that need its tools flow
    now = world.hub.clock()
    report = orchestrator.ClaimReport(uuid.UUID(nxt.session), agent.agent_id, "claimed", True, "restored", now)
    with world.hub.pool.connection() as connection, connection.transaction():
        assert orchestrator.report_claim(connection, uuid.UUID(scene.device.id), report, world.hub.clock()) is None
    with world.hub.pool.connection() as connection:
        assert hosted.connected(connection, uuid.UUID(nxt.session), uuid.UUID(scene.user.id)) is True
    assert me(scene.user)["orchestrator"]["status"]["phase"] == "running"
    # a later resume of the session changes nothing: the takeover is done once
    transition(nxt, "idle")
    transition(nxt, "suspended")
    transition(nxt, "resuming")
    transition(nxt, "working")
    assert len([t for t in _takeovers(scene) if t[1]["step"] == "taken"]) == 1


@pytest.mark.parametrize("case", ["person_stop", "closed_task", "closed_after_park", "re_paired", "revoked", "bound"])
def test_a_parked_orchestrator_is_never_taken_over_where_the_decision_does_not_allow_it(
    world: World, fleet: Fleet, case: str
) -> None:
    """The limits of the owner's decision of 2026-12-22: a session a person stopped and a closed task end the
    orchestrator as before; a pairing the owner made anew, one the owner revoked, and one nobody took over within the
    bound are never taken over."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    if case == "person_stop":
        _person_stopped(scene)
    if case == "closed_task":
        closing = "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s"
        execute(world.hub, closing, world.hub.clock(), scene.task)
    transition(scene, "stopped")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    if case in ("person_stop", "closed_task"):
        assert (row["state"], row["revoked_reason"]) == ("revoked", "session_ended")
        assert _takeovers(scene) == []
        assert _withdrawn(scene) == [str(agent.agent_id)]
        return
    assert row["state"] == "active"
    assert _withdrawn(scene) == []  # parked: the device keeps its state
    nxt = _next_main(scene, state="working" if case == "re_paired" else "vm_ready")
    if case == "re_paired":
        register(nxt)  # the owner opened the page and paired the new session: new keys are registered
    if case == "revoked":
        assert scene.user.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code in (200, 204)
    if case == "closed_after_park":
        # the owner closes the task after its session parked the pairing: the next main session (a reopen, ADR-763)
        # finds nothing to take over
        closed = scene.user.browser.post(f"/v1/tasks/{scene.task}/close", json={})
        assert closed.status_code == 200, closed.text
        row = agent_row(scene.hub, agent.agent_id)
        assert row is not None
        assert (row["state"], row["revoked_reason"]) == ("revoked", "session_ended")
    if case == "bound":
        world.hub.clock.advance(orchestrator.TAKEOVER_BOUND_SECONDS + 1)
        with world.hub.pool.connection() as connection, connection.transaction():
            assert orchestrator.expire_restores(connection, world.hub.clock()) == [
                (uuid.UUID(scene.user.id), agent.agent_id)
            ]
    if case not in ("re_paired", "closed_after_park"):  # a closed task's session takes no transition
        transition(nxt, "working")
    if case == "closed_after_park":
        with world.hub.pool.connection() as connection, connection.transaction():
            assert orchestrator.take_over(connection, uuid.UUID(nxt.session), world.hub.clock()) == (False, [])
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert row["state"] == "revoked"
    assert str(row["session_id"]) == scene.session  # never bound to the new session
    steps = [detail["step"] for _agent, detail in _takeovers(scene)]
    dropped = ("re_paired", "closed_after_park")
    assert steps == (["parked", "dropped"] if case in dropped else ["parked"])
    # the device is told to delete the state it keeps, also one that was away for longer than any bound
    assert _withdrawn(scene) == [str(agent.agent_id)]
    world.hub.clock.advance(3 * orchestrator.TAKEOVER_BOUND_SECONDS)
    assert _withdrawn(scene) == [str(agent.agent_id)]


def test_a_withdrawn_takeover_stays_listed_after_a_new_request(world: World, fleet: Fleet) -> None:
    """The next session took the orchestrator over, but its device has not adopted it yet. The owner revokes it and asks
    for a new one on that running session: the device is told of the revoked pairing as well as of the new keys, else
    it would keep the parked state."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "stopped")
    nxt = _next_main(scene)
    transition(nxt, "working")
    assert scene.user.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code == 200
    world.hub.clock.advance(1)
    assert nxt.request().status_code == 200
    with world.hub.pool.connection() as connection:
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), world.hub.clock())
    assert work == [
        {"session_id": nxt.session, "step": "revoked", "pairing_id": str(agent.agent_id)},
        {"session_id": nxt.session, "step": "keys", "pairing_id": None},
    ]


def test_an_orchestrator_revoked_while_its_session_is_paused_is_listed_once_it_runs(world: World, fleet: Fleet) -> None:
    """Review 1 of #2583: no guest can be told during a pause. The device hears of the revocation when the session runs
    again, before the owner's new request, so the guest gives up its claim and takes new keys."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "idle")
    transition(scene, "suspended")
    assert scene.user.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code == 200
    assert _withdrawn(scene) == []
    transition(scene, "resuming")
    assert _withdrawn(scene) == []
    transition(scene, "working")
    assert _withdrawn(scene) == [str(agent.agent_id)]
    world.hub.clock.advance(1)
    assert scene.request().status_code == 200
    with world.hub.pool.connection() as connection:
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), world.hub.clock())
    assert [item["step"] for item in work] == ["revoked", "keys"]


def test_the_list_of_withdrawn_orchestrators_is_bounded(world: World, fleet: Fleet) -> None:
    """The device state names the newest `WITHDRAWN_LISTED` revoked pairings, oldest of them first."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "stopped")
    assert scene.user.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code == 200
    execute(
        world.hub,
        "INSERT INTO hub.agent SELECT (jsonb_populate_record(a, jsonb_build_object('id', '00000000-0000-7000-9000-'"
        " || lpad(i::text, 12, '0'), 'gen', i + 10, 'revoked_at', a.revoked_at + make_interval(secs => i)))).*"
        " FROM hub.agent a, generate_series(1, %s) i WHERE a.id = %s",
        orchestrator.WITHDRAWN_LISTED,
        agent.agent_id,
    )
    expected = [f"00000000-0000-7000-9000-{i:012d}" for i in range(1, orchestrator.WITHDRAWN_LISTED + 1)]
    assert _withdrawn(scene) == expected


def test_a_revocation_during_a_long_pause_is_listed_behind_newer_ones(world: World, fleet: Fleet) -> None:
    """Review 1 of #2583: `WITHDRAWN_LISTED` newer revocations on the device push the paused session's pairing out of
    the newest ones. Its guest is told all the same once the session runs, before the new request, and only once."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "idle")
    transition(scene, "suspended")
    assert scene.user.browser.delete(f"/v1/me/agents/{agent.agent_id}").status_code == 200
    _task, ended = insert_session(scene.hub, scene.draft, scene.user, scene.device, state="stopped")
    execute(
        world.hub,
        "INSERT INTO hub.agent SELECT (jsonb_populate_record(a, jsonb_build_object('id', '00000000-0000-7000-9000-'"
        " || lpad(i::text, 12, '0'), 'gen', i + 10, 'session_id', %s::text,"
        " 'revoked_at', a.revoked_at + make_interval(secs => i)))).*"
        " FROM hub.agent a, generate_series(1, %s) i WHERE a.id = %s",
        ended,
        orchestrator.WITHDRAWN_LISTED,
        agent.agent_id,
    )
    transition(scene, "resuming")
    assert _withdrawn(scene) == []
    transition(scene, "working")
    assert _withdrawn(scene) == [str(agent.agent_id)]
    world.hub.clock.advance(1)
    assert scene.request().status_code == 200
    with world.hub.pool.connection() as connection:
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), world.hub.clock())
    assert len(work) == orchestrator.WITHDRAWN_LISTED + 2
    assert [(item["session_id"], item["step"]) for item in work[-2:]] == [
        (scene.session, "revoked"),
        (scene.session, "keys"),
    ]


def test_the_platform_s_failed_starts_of_40_hours_do_not_end_the_connection(world: World, fleet: Fleet) -> None:
    """The owner's orchestrator of 2026-12-22: its session ended with `device_failed`, the starts after it failed with
    `model_access_unavailable`, and the one that worked came about 40 hours after the end. Every placement prefers the
    device that keeps the state, and that session takes the orchestrator over without the owner."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    ended = scene.session
    transition(scene, "failed", "device_failed")
    task, owner = uuid.UUID(scene.task), uuid.UUID(scene.user.id)
    for _attempt in range(3):
        world.hub.clock.advance(13 * 3600)
        with world.hub.pool.connection() as connection, connection.transaction():
            now = world.hub.clock()
            assert orchestrator.expire_restores(connection, now) == []
            assert load.preference(connection, task, None, owner, now) == load.Pin(scene.device.id)
            chosen = load.Pin("chosen")  # an operator's choice stays first
            assert load.preference(connection, task, chosen, owner, now) == chosen
        transition(_next_main(scene, state="requested"), "failed", "model_access_unavailable")
    nxt = _next_main(scene)
    transition(nxt, "working")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], str(row["session_id"]), row["vm_claim"]) == ("active", nxt.session, "missing")
    taken = {"agent": str(agent.agent_id), "step": "taken", "from_session": ended}
    assert _takeovers(scene)[-1] == (str(agent.agent_id), taken)
    with world.hub.pool.connection() as connection:
        now = world.hub.clock()
        work = orchestrator.pending(connection, uuid.UUID(scene.device.id), now)
        assert work == [{"session_id": nxt.session, "step": "restore", "pairing_id": str(agent.agent_id)}]
        assert load.preference(connection, task, None, owner, now) is None  # nothing is parked any more


def test_a_session_on_another_device_leaves_the_orchestrator_parked_for_its_own(world: World, fleet: Fleet) -> None:
    """The next session runs on another device, where the state is not: it is not connected, nothing is ordered there,
    and the orchestrator is not lost for it - the session after it, on the device that keeps the state, takes it over.
    """
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "failed", "device_failed")
    elsewhere = _next_main(scene, world.device("platform"))
    transition(elsewhere, "working")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], str(row["session_id"])) == ("active", scene.session)
    with world.hub.pool.connection() as connection:
        now, owner = world.hub.clock(), uuid.UUID(scene.user.id)
        for device in (scene.device, elsewhere.device):
            assert orchestrator.pending(connection, uuid.UUID(device.id), now) == []
        assert hosted.connected(connection, uuid.UUID(elsewhere.session), owner) is False
    transition(elsewhere, "failed", "stalled")
    back = _next_main(scene)
    transition(back, "working")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], str(row["session_id"])) == ("active", back.session)
    assert [detail["step"] for _agent, detail in _takeovers(scene)] == ["parked", "taken"]


@pytest.mark.parametrize("state", ["no_device", "vm_ready", "working", "ended"])
def test_a_person_s_stop_of_the_next_session_ends_the_parked_orchestrator(
    world: World, fleet: Fleet, state: str
) -> None:
    """Reviews of #2583: the next session waits for a device, starts, runs or ended on another, and a person stops it.
    What the session before parked ends with the order, before any end is reported, so a later session on the first
    device never takes it over; that device is told to delete the state. An `interrupt` ends nothing."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "failed", "device_failed")
    elsewhere = _next_main(scene, world.device("platform"), "requested" if state == "no_device" else "vm_ready")
    if state == "no_device":
        execute(world.hub, "UPDATE hub.session SET device_id = NULL WHERE id = %s", elsewhere.session)
    if state == "working":
        transition(elsewhere, "working")
    if state == "ended":  # by itself, before the person's stop arrives
        transition(elsewhere, "failed", "stalled")
    control = f"/v1/sessions/{elsewhere.session}/control"
    assert scene.user.browser.post(control, json={"action": "interrupt"}).status_code == 200
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert row["state"] == "active"
    assert scene.user.browser.post(control, json={"action": "stop"}).status_code == 200
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"]) == ("revoked", "session_ended")
    assert _withdrawn(scene) == [str(agent.agent_id)]
    transition(_next_main(scene), "working")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], str(row["session_id"])) == ("revoked", scene.session)
    assert [detail["step"] for _agent, detail in _takeovers(scene)] == ["parked", "dropped"]


def test_new_keys_of_the_owner_on_another_device_end_the_parked_orchestrator(world: World, fleet: Fleet) -> None:
    """The owner connects the session on the other device on the page: the parked orchestrator is revoked (`replaced`)
    and its device is no preference any more, so a later session there never gets the old pairing back."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "stopped")
    elsewhere = _next_main(scene, world.device("platform"), state="working")
    register(elsewhere)
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"]) == ("revoked", "replaced")
    with world.hub.pool.connection() as connection:
        task, owner = uuid.UUID(scene.task), uuid.UUID(scene.user.id)
        assert load.preference(connection, task, None, owner, world.hub.clock()) is None


def test_a_completing_page_ends_the_parked_orchestrator_of_the_task_it_closes(world: World, fleet: Fleet) -> None:
    """ADR-1191 (V9) with ADR-940 section 7: the rule of `completion.complete_all` - a completing page of
    `POST /v1/device/pr-outcomes` and the job `contexts.pulls_done` - closes a hosted orchestrator's task whose session
    parked its pairing; the revocation `close_tasks` leaves to `completion._close_all` (`deferred`) runs after the stop
    of the sessions: the agent is revoked `session_ended`, audited `agent.takeover` `dropped`, and its streams are
    closed (`close_keys`)."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    transition(scene, "stopped")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["vm_claim"]) == ("active", "missing")  # parked
    world.hub.clock.advance(1)
    now = world.hub.clock()
    execute(
        world.hub,
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, %s, 'merged', %s, %s)",
        scene.draft.default_wg,
        f"w{0:041d}A",
        scene.task,
        scene.session,
        now,
        now,
        now,
    )
    effects = Effects()
    with world.hub.pool.connection() as connection, connection.transaction():
        verdicts = completion.complete_all(connection, [uuid.UUID(scene.task)], now, effects)
    assert verdicts == {uuid.UUID(scene.task): completion.Verdict(completion.COMPLETED)}
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"]) == ("revoked", "session_ended")
    assert [detail["step"] for _agent, detail in _takeovers(scene)] == ["parked", "dropped"]
    closing = [(audience.id, data) for audience, frame, data, _wg in effects.frames if frame == CLOSE_KEYS]
    assert closing == [(scene.user_id, {"key_ids": [agent.key_id]})]


FORMERLY_REFUSED_WRITES = [
    ("POST", "/v1/orgs/{org}/log"),  # members, workgroups, devices
    ("POST", "/v1/events"),  # whiteboards, profiles, the sealed fields of a task
    ("PUT", "/v1/tasks/{task}/fields"),  # urgency, status, assignee, topic of a task
    ("PUT", "/v1/me/credentials/{kind}"),  # credentials
    ("POST", "/v1/device-requests"),  # GitHub through the device, mail checks
    ("PUT", "/v1/tasks/{task}/agent-profile"),
    ("POST", "/v1/community/messages"),
    ("PUT", "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge"),
    ("POST", "/v1/workgroups/{wg}/merge-orders"),
]
"""Writes ADR-320 section 3 refused to the hosted orchestrator's agent; ADR-1528 admits them for its user."""


def test_the_hosted_agent_passes_every_route_of_its_user_but_the_exceptions() -> None:
    """ADR-1528: the hosted orchestrator's agent passes every route its user's other agents pass, apart from the
    person's steps (`ORCHESTRATOR_EXCEPTIONS`); reads and the agent's own routes stay."""
    assert agent_allowed("GET", "/v1/tasks/{task}", "browser", "active", in_session=True)
    assert agent_allowed("HEAD", "/v1/tasks/{task}", "browser", "active", in_session=True)
    assert agent_allowed("POST", "/v1/agent/identity", "agent", "active", in_session=True)
    for method, path in FORMERLY_REFUSED_WRITES:
        assert agent_allowed(method, path, "browser", "active", in_session=True), (method, path)
        assert agent_allowed(method, path, "browser", "active")  # every other agent as before
    for method, path in ORCHESTRATOR_EXCEPTIONS:
        assert not agent_allowed(method, path, "browser", "active", in_session=True), (method, path)
    # an agent of a person keeps the routes of its user
    assert agent_allowed("DELETE", "/v1/me/agents", "browser", "active")
    assert not agent_allowed("PUT", "/v1/tasks/{task}/fields", "browser", "confirmed", in_session=True)


def _ordinary_task(scene: Scene, user: Actor | None = None, draft: OrgDraft | None = None) -> str:
    """An ordinary task of the scene's user (or of `user` in `draft`), created through the route."""
    owner, where = user or scene.user, draft or scene.draft
    plain = {key: value for key, value in body(where, owner).items() if key != "orchestrator"}
    response = create(owner, plain)
    assert response.status_code == 200, response.text
    return str(plain["task_id"])


def test_the_hosted_agent_edits_a_task_of_its_user_audited_as_its_agent(world: World, fleet: Fleet) -> None:
    """ADR-1528 (the owner's words: "bitte diese beiden pr und deren task als hoch dringend klassifizieren"): the
    orchestrator sets a task's urgency, status and other fields for its user, through the real gate and handler, and
    the audit names its agent; a task of a workgroup its user may not write is refused (`403`), as for the user."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    task = _ordinary_task(scene)
    answer = client.put(f"/v1/tasks/{task}/fields", json={"urgency": "high", "status": "todo"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["task"]["urgency"] == "high"
    audited = rows(
        scene.hub,
        "SELECT actor_id::text, agent_id::text FROM hub.audit WHERE action = 'task.fields' AND task_id = %s",
        task,
    )
    assert audited == [(scene.user.id, str(agent.agent_id))]
    # another person's task: the user reads none of it, so neither does the user's orchestrator
    stranger = world.user()
    elsewhere = world.private_org(stranger)
    foreign = _ordinary_task(scene, stranger, elsewhere)
    refused(client.put(f"/v1/tasks/{foreign}/fields", json={"urgency": "high"}), 403, "forbidden")
    refused(scene.user.browser.put(f"/v1/tasks/{foreign}/fields", json={"urgency": "high"}), 403, "forbidden")
    assert rows(scene.hub, "SELECT urgency FROM hub.task WHERE id = %s", foreign) == [("normal",)]


# the refusal as built without the step confirmation; with it on, `hub/stepconfirm/test_step_confirmation.py`
@pytest.mark.parametrize("switches", [STEP_CONFIRMATION_OFF], ids=["step-confirmation-off"])
def test_a_session_paired_agent_never_confirms_an_organization(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1528 section 3 (ADR-082 section 9.1): a batch of the org log with a `trust` entry from the hosted
    orchestrator or a main orchestrator made from a session is `403 forbidden` before anything is appended; any other
    batch of theirs goes on to the append, as does a person's `trust`."""
    appended: list[object] = []

    def recorded(context: Any, org_id: Any, appender: Any, body: Any) -> Any:
        appended.append(body)
        raise HubError("conflict")

    monkeypatch.setattr(org_routes, "_append", recorded)
    scene = hosted_scene(world, fleet)
    plain = build(world, fleet)
    trust = {"expected_seq": 0, "entries": [{"body": {"type": "trust"}}], "wraps": [], "events": []}
    other = {"expected_seq": 0, "entries": [{"body": {"type": "wg_rename"}}], "wraps": [], "events": []}
    for client, draft in (
        (orchestrator_of(scene).client(scene.hub), scene.draft),
        (orchestrator_of(plain).client(plain.hub), plain.draft),
    ):
        path = f"/v1/orgs/{draft.id}/log"
        refused(client.post(path, json=trust, extensions=NOT_CONTRACT), 403, "forbidden")
        assert appended == []
        client.post(path, json=other, extensions=NOT_CONTRACT)
        assert len(appended) == 1
        appended.clear()
    scene.user.browser.post(f"/v1/orgs/{scene.draft.id}/log", json=trust, extensions=NOT_CONTRACT)
    assert len(appended) == 1
    assert trust_entry({"type": "trust"})
    assert not trust_entry({"type": "join"})
    assert not trust_entry(None)


@pytest.mark.parametrize("switches", [STEP_CONFIRMATION_OFF], ids=["step-confirmation-off"])  # the built refusal
def test_the_hosted_agent_is_refused_only_the_steps_of_the_person(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    assert client.get("/v1/me/orchestrator").status_code == 200
    # the account's security and the passkey approval of a session's orchestrator stay with the person
    refused(client.delete("/v1/me/agents"), 403, "forbidden")
    refused(client.delete(f"/v1/me/agents/{agent.agent_id}"), 403, "forbidden")
    refused(client.post(f"/v1/sessions/{scene.session}/orchestrator", json={}), 403, "forbidden")
    refused(client.post("/v1/me/credentials/rotate", json={}, extensions=NOT_CONTRACT), 403, "forbidden")
    # the laptop bridge: its own handler refuses an agent of a session, with its reason (ADR-904 section 4)
    switched = client.put("/v1/me/host", json={"enabled": True}, extensions=NOT_CONTRACT)
    refused(switched, 403, "forbidden", "personal_agent_only")
    # the person's approvals of a vault item and a mailbox: neither confirmed nor switched off by the orchestrator
    item = new_id()
    for path in (
        f"/v1/vault/items/{item}/vm/sessions/{scene.session}",
        f"/v1/vault/items/{item}/vm",
        f"/v1/vault/items/{item}/send",
        f"/v1/mailboxes/{item}/write",
    ):
        refused(client.put(path, json={}, extensions=NOT_CONTRACT), 403, "forbidden")
    # everything else of its user passes the gate; the handler judges the body and the rights
    for method, path, sent in (
        ("POST", f"/v1/orgs/{scene.draft.id}/log", {}),
        ("POST", f"/v1/sessions/{scene.session}/control", {"action": "x"}),
        ("PUT", f"/v1/tasks/{scene.task}/fields", {"urgency": 7}),
    ):
        answer = client.request(method, path, json=sent, extensions=NOT_CONTRACT)
        assert answer.json().get("detail") != {"reason": "orchestrator"}, answer.text
        assert answer.status_code != 403 or answer.json().get("error") != "forbidden", (method, path, answer.text)
    assert agent_row(scene.hub, agent.agent_id)["state"] == "active"  # type: ignore[index]
    # a main orchestrator made from an ordinary session is refused the same steps of the person (ADR-1528 section 2:
    # the agent tool's `api` in a session reaches no other route), and keeps every other route of its user
    plain = build(world, fleet)
    other = orchestrator_of(plain).client(plain.hub)
    refused(other.delete("/v1/me/agents"), 403, "forbidden")
    refused(other.post("/v1/me/credentials/rotate", json={}, extensions=NOT_CONTRACT), 403, "forbidden")
    refused(
        other.put(f"/v1/vault/items/{new_id()}/confirmations/{new_id()}", json={}, extensions=NOT_CONTRACT),
        403,
        "forbidden",
    )
    answer = other.post(f"/v1/orgs/{plain.draft.id}/log", json={}, extensions=NOT_CONTRACT)
    assert answer.status_code != 403 or answer.json().get("error") != "forbidden", answer.text
    # an agent of the person outside any session keeps the person's steps (ADR-056 section 4)
    assert agent_allowed("DELETE", "/v1/me/agents", "browser", "active")


def test_the_hosted_agent_switches_a_mode_on_for_its_user(world: World, fleet: Fleet) -> None:
    """ADR-1528: the orchestrator switches a working mode on for its user (the owner's example `auto_merge`), recorded
    as the user's choice through the user's agent (`tool`), and off with the reason `person`; another session's agent
    still needs the instruction (`mode_needs_instruction`, ADR-098 section 3)."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    state = scene.hub.app.state
    state.hub = replace(state.hub, config=replace(state.hub.config, modes_test=True))
    task = _ordinary_task(scene)
    switched = client.put(f"/v1/tasks/{task}/modes/test", json={})
    assert switched.status_code == 200, switched.text
    stored = "SELECT state, way, chosen_by::text FROM hub.task_mode WHERE task_id = %s AND mode = 'test'"
    assert rows(scene.hub, stored, task) == [("on", "tool", scene.user.id)]
    off = client.delete(f"/v1/tasks/{task}/modes/test")
    assert off.status_code == 200, off.text
    ended = "SELECT state, reason, changed_by::text FROM hub.task_mode WHERE task_id = %s AND mode = 'test'"
    assert rows(scene.hub, ended, task) == [("off", "person", scene.user.id)]
    # the agent of an ordinary session (a main orchestrator made by hand) is a session
    plain = build(world, fleet)
    other = orchestrator_of(plain)
    refused(other.client(plain.hub).put(f"/v1/tasks/{plain.task}/modes/test", json={}), 403, "mode_needs_instruction")


def test_the_hosted_agent_sets_a_monitor_as_its_user(world: World, fleet: Fleet) -> None:
    """ADR-1528 (replacing ADR-940 section 7's pause and resume only): the orchestrator pauses, resumes and sets the
    interval and the bounds of a monitor for its user, as the user does."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    path = f"/v1/tasks/{scene.task}/monitor"
    # the mode `monitor` is offered only in test environments until its execution package (`modes.catalog`)
    state = scene.hub.app.state
    state.hub = replace(state.hub, config=replace(state.hub.config, modes_test=True))
    assert scene.user.browser.put(f"/v1/tasks/{scene.task}/modes/monitor", json={}).status_code == 200
    paused = client.put(path, json={"paused": True})
    assert paused.status_code == 200, paused.text
    assert (paused.json()["monitor"]["state"], paused.json()["monitor"]["reason"]) == ("paused", "person")
    resumed = client.put(path, json={"paused": False, "interval_s": 300, "wakes_per_hour": 2})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["monitor"]["state"] == "running"
    stored = rows(scene.hub, "SELECT interval_s, wakes_per_hour FROM hub.monitor WHERE task_id = %s", scene.task)
    assert stored == [(300, 2)]


@pytest.mark.parametrize("switches", [STEP_CONFIRMATION_OFF], ids=["step-confirmation-off"])  # the built limit
def test_the_hosted_agent_keeps_its_limit_after_a_newer_hosted_task(world: World, fleet: Fleet) -> None:
    """The limit comes from the profile of the agent's own task, which never changes, not from the rows of the hosted
    orchestrators (`hosted_rows.ROWS`), of which `hub.hosted_orchestrator` names the newest task: the agent of the
    closed task's session, still active while that session stops, keeps it. Since ADR-763 the hub creates no newer one
    for the user (`exists`), and `hub.hosted_orchestrator_task` holds one row per user; the newer task is a row of the
    rollout that only the table of 0053 names."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    assert client.post(f"/v1/tasks/{scene.task}/close", json={}).status_code == 200
    refused(create(scene.user, body(scene.draft, scene.user)), 409, "orchestrator_unavailable", hosted.EXISTS)
    newer, _session = rollout(world, scene.user, scene.draft)
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator") == [(newer,)]
    assert rows(world.hub, "SELECT state FROM hub.session WHERE id = %s", scene.session) == [("stopping",)]
    assert agent_row(scene.hub, agent.agent_id)["state"] == "active"  # type: ignore[index]
    refused(client.delete("/v1/me/agents"), 403, "forbidden")
    # the old task's profile stays as it is: the person and the agent both get the lock
    for profile in ("development", None):
        answer = scene.user.browser.put(f"/v1/tasks/{scene.task}/agent-profile", json={"profile": profile})
        refused(answer, 403, "forbidden", "orchestrator")
        changed = client.put(f"/v1/tasks/{scene.task}/agent-profile", json={"profile": profile})
        refused(changed, 403, "forbidden", "orchestrator")
    # an ordinary task never gets the built-in profile by a change
    plain = build(world, fleet)
    given = plain.user.browser.put(f"/v1/tasks/{plain.task}/agent-profile", json={"profile": ORCHESTRATOR})
    refused(given, 403, "forbidden", "orchestrator")
    assert rows(world.hub, "SELECT agent_profile FROM hub.task WHERE id = %s", plain.task) == [(None,)]


def test_closing_one_of_two_leaves_the_other(world: World, fleet: Fleet) -> None:
    """ADR-763 section 4: a user with two hosted orchestrators on the same device, the second one a row of the rollout
    (`rollout`); closing the newer one's task leaves the older one's agent active, and the older one, still open,
    becomes the one named."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    world.hub.clock.advance(1)
    second, second_session = rollout(world, scene.user, scene.draft, scene.device)
    named = me(scene.user)["orchestrator"]
    assert (named["task_id"], named["session"]["session_id"], named["agent"]) == (second, second_session, None)
    response = scene.user.browser.post(f"/v1/tasks/{second}/close", json={})
    assert response.status_code == 200, response.text
    named = me(scene.user)["orchestrator"]
    assert (named["task_id"], named["agent"]["state"]) == (scene.task, "active")
    row = agent_row(scene.hub, agent.agent_id)
    assert row is not None
    assert (row["state"], row["revoked_reason"]) == ("active", None)


def test_the_view_without_a_session_and_for_an_agent_of_the_user(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    execute(world.hub, "DELETE FROM hub.session WHERE id = %s", scene.session)
    found = me(scene.user)["orchestrator"]
    assert (found["session"], found["agent"]) == (None, None)
    assert found["task_state"] == "working"
    assert (found["status"]["phase"], found["status"]["resumable"]) == ("ended", True)
    with world.hub.pool.connection() as connection:
        assert not hosted.is_hosted_session(connection, uuid.UUID(new_id()))
        assert hosted.is_hosted_task(connection, uuid.UUID(scene.task))
        hosted.locked(connection, uuid.UUID(new_id()), "review")  # another task's profile may change
        with pytest.raises(HubError) as refused_change:
            hosted.locked(connection, uuid.UUID(new_id()), ORCHESTRATOR)  # never given by a change
        assert refused_change.value.detail == {"reason": "orchestrator"}


# --- the computed status (ADR-320 section 1a) -------------------------------------------------------------------------


def status_of(scene: Scene) -> dict[str, Any]:
    found: dict[str, Any] = me(scene.user)["orchestrator"]["status"]
    return found


def test_the_status_follows_the_session_through_the_real_transitions(world: World, fleet: Fleet) -> None:
    """The page's states through the real path: transitions at the hub, `GET /v1/me/orchestrator` answers."""
    scene = hosted_scene(world, fleet)
    # the scene's session works and has no agent yet: the page approves it in the background
    assert status_of(scene)["phase"] == "connecting"
    agent = orchestrator_of(scene)
    assert agent is not None
    running = status_of(scene)
    assert (running["phase"], running["step"], running["reason"], running["resumable"]) == (
        "running",
        None,
        None,
        False,
    )
    transition(scene, "idle")
    transition(scene, "suspended")
    idle = status_of(scene)
    assert (idle["phase"], idle["reason"], idle["until"], idle["resumable"]) == ("paused", None, None, True)
    transition(scene, "resuming")
    resuming = status_of(scene)
    assert (resuming["phase"], resuming["step"], resuming["resumable"]) == ("starting", "resuming", False)
    assert resuming["since"] >= idle["since"]
    transition(scene, "working")
    transition(scene, "suspended", "credit_exhausted")
    credit = status_of(scene)
    assert (credit["phase"], credit["reason"], credit["resumable"]) == ("paused", "credit_exhausted", False)
    transition(scene, "resuming")
    transition(scene, "stopping")
    assert status_of(scene)["phase"] == "stopping"
    transition(scene, "failed", "agent_exited")
    ended = status_of(scene)
    assert (ended["phase"], ended["reason"], ended["resumable"]) == ("ended", "agent_exited", True)
    # a closed one stays the user's one (ADR-763 section 5): named as closed and resumable, outside the old list
    after = user_closes(scene)
    assert after["orchestrators"] == []
    assert (after["orchestrator"]["task_id"], after["orchestrator"]["status"]["phase"]) == (scene.task, "closed")
    assert after["orchestrator"]["status"]["resumable"] is True


def test_a_pause_after_a_turn_the_model_provider_refused_names_no_reason_of_the_pause(
    world: World, fleet: Fleet
) -> None:
    """The row of a suspended session keeps the stop of its last turn (ADR-4581): the status names it as no reason of
    the pause, and a prompt still continues the session."""
    scene = hosted_scene(world, fleet)
    assert orchestrator_of(scene) is not None
    transition(scene, "idle", "model_rate_limit")
    transition(scene, "suspended")
    stored = rows(world.hub, "SELECT state, state_reason FROM hub.session WHERE task_id = %s", scene.task)
    assert stored == [("suspended", "model_rate_limit")]
    paused = status_of(scene)
    assert (paused["phase"], paused["reason"], paused["until"], paused["resumable"]) == ("paused", None, None, True)


def user_closes(scene: Scene) -> dict[str, Any]:
    assert scene.user.browser.post(f"/v1/tasks/{scene.task}/close", json={}).status_code == 200
    return me(scene.user)


def quota_pause(scene: Scene, until: datetime) -> None:
    now = scene.hub.clock()
    with scene.hub.pool.connection() as connection, connection.transaction():
        applied = apply(
            connection,
            scene.session,
            "suspended",
            "model_quota_exhausted",
            now,
            received_at=now,
            reported_by=scene.device.id,
            wait=(until, False),
        )
    applied.effects.flush()


def test_a_quota_pause_names_when_it_ends_and_is_resumable_once_it_ended(world: World, fleet: Fleet) -> None:
    """2026-12-04: the page said "wird gestartet" for a session paused for model quota; it now says paused, until when,
    and offers the resume once the time has passed."""
    scene = hosted_scene(world, fleet)
    orchestrator_of(scene)
    transition(scene, "idle")
    now = world.hub.clock()
    quota_pause(scene, now + timedelta(hours=1))
    paused = status_of(scene)
    assert (paused["phase"], paused["reason"], paused["resumable"]) == ("paused", "model_quota_exhausted", False)
    assert paused["until"] == format_time(now + timedelta(hours=1))
    with world.hub.pool.connection() as connection:
        later = hosted.view(connection, uuid.UUID(scene.user.id), now + timedelta(hours=2))
    assert later["orchestrator"]["status"]["resumable"] is True
    # the runner ended the pause (`wait_until` cleared, the reason stays until the next transition): resumable at once,
    # because an idle session paused for quota stays suspended until its next prompt
    quota_pause(scene, None)  # type: ignore[arg-type]
    ended = status_of(scene)
    assert (ended["resumable"], ended["prompt_waiting"]) == (True, False)
    # the page's resume prompt waits for the session: never offered a second time
    wg = scene.draft.default_wg
    event = scene.draft.event(scene.user, "prompt", scope="wg", scope_id=wg, wg=wg, task=scene.task)
    sent = scene.user.browser.post(f"/v1/tasks/{scene.task}/prompts", json={"event": event})
    assert sent.status_code == 200, sent.text
    waits = status_of(scene)
    assert (waits["phase"], waits["resumable"], waits["prompt_waiting"]) == ("paused", False, True)


def test_an_interrupted_session_waits_for_its_failover(world: World, fleet: Fleet) -> None:
    """A main session whose device failed is neither running nor starting: the platform continues it (ADR-087)."""
    scene = hosted_scene(world, fleet)
    orchestrator_of(scene)
    assert status_of(scene)["phase"] == "running"
    execute(world.hub, "UPDATE hub.session SET interrupted_at = %s WHERE id = %s", world.hub.clock(), scene.session)
    waiting = status_of(scene)
    assert (waiting["phase"], waiting["reason"], waiting["resumable"]) == ("waiting", "device_failed", False)


def test_a_start_names_its_step_and_the_tasks_waiting_reason(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    execute(world.hub, "UPDATE hub.session SET state = 'vm_assigning' WHERE id = %s", scene.session)
    execute(
        world.hub,
        "UPDATE hub.task SET state = 'scheduling', state_reason = 'capacity_exhausted' WHERE id = %s",
        scene.task,
    )
    queued = status_of(scene)
    assert (queued["phase"], queued["step"], queued["reason"]) == ("starting", "vm_assigning", "capacity_exhausted")
    execute(world.hub, "UPDATE hub.task SET state = 'starting', state_reason = NULL WHERE id = %s", scene.task)
    starting = status_of(scene)
    assert (starting["phase"], starting["step"], starting["reason"]) == ("starting", "vm_assigning", None)


def test_the_status_function_judges_every_phase() -> None:
    now = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)
    base = hosted.Facts("working", None, now)
    # a closed one stays the user's one: a prompt reopens its task (ADR-763 section 5)
    assert hosted.status(hosted.Facts("closed", None, now), now) == hosted.Status("closed", now, resumable=True)
    assert hosted.status(base, now) == hosted.Status("ended", now, resumable=True)
    # a session without a transition counts from the task's time
    assert hosted.status(replace(base, session_state="working"), now).since == now
    paused = replace(base, session_state="suspended", session_reason="budget_exceeded", session_since=now)
    assert hosted.status(paused, now).resumable is False
    # `until` belongs to a quota pause only
    other = replace(paused, session_reason="model_switched", wait_until=now + timedelta(hours=1))
    assert (hosted.status(other, now).until, hosted.status(other, now).resumable) == (None, True)
    # a prompt an ended session holds is never delivered by itself: the next prompt starts the new main session
    assert hosted.status(replace(base, prompt_waiting=True), now).resumable is True
    ended = replace(base, session_state="failed", session_reason="agent_exited", prompt_waiting=True)
    assert (hosted.status(ended, now).resumable, hosted.status(ended, now).prompt_waiting) == (True, False)
    # a failed-over session names the prompt that waits for it
    moved = replace(base, session_state="working", interrupted=True, prompt_waiting=True)
    assert (hosted.status(moved, now).phase, hosted.status(moved, now).prompt_waiting) == ("waiting", True)
    assert hosted.Status("running", now).as_json() == {
        "phase": "running",
        "step": None,
        "since": format_time(now),
        "reason": None,
        "until": None,
        "resumable": False,
        "prompt_waiting": False,
    }
