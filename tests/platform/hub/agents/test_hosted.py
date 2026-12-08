"""U-HUB-agents (the hosted orchestrators, ADR-320, ADR-432 section 7; 11-agent-access.md section 11a): `POST /v1/tasks`
with `orchestrator: true` creates one more hosted orchestrator of the user in the user's private organization with the
built-in profile `orchestrator` (audit `task.create` with `orchestrator`), any number of them, and closing one closes
only its task; `GET /v1/me/orchestrator` lists those whose task is not closed, newest first, each with its task, newest
main session and that session's agent (with its last use), and names the newest for older clients; the profile never
changes; the confirmation of its session pairing needs no pairing-tagged login (the browser session of the person
suffices), every other pairing still does; a suspend keeps its orchestrator, stopped still revokes it. Attacks: another
organization, an agent of the user, another user."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.agents import hosted
from agent_hub.agents.scope import ORCHESTRATION_WRITES, agent_allowed
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.profiles import store as profiles_store
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR, Profile
from agent_hub.sessions.transitions import apply
from tests.platform.hub.agents.own import confirm_body, submitted
from tests.platform.hub.agents.support import agent_row, rows
from tests.platform.hub.agents.test_orchestrator import (
    Scene,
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
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id

NOT_CONTRACT = {"contract": False}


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


def created(world: World, user: Actor, draft: OrgDraft, count: int) -> list[dict[str, Any]]:
    """`count` hosted orchestrators of `user`, one second apart (oldest first)."""
    sent = []
    for _ in range(count):
        item = body(draft, user)
        response = create(user, item)
        assert response.status_code == 200, response.text
        sent.append(item)
        world.hub.clock.advance(1)
    return sent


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
    assert task["agent_profile"]["operations"] == []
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


def test_a_user_has_any_number_of_hosted_orchestrators(world: World) -> None:
    """ADR-432 section 7: a second and a third one next to the first, listed newest first; closing one closes only its
    task and leaves the others listed; the newest open one is `orchestrator` for older clients."""
    user = world.user()
    draft = world.private_org(user)
    sent = created(world, user, draft, 3)
    ids = [item["task_id"] for item in reversed(sent)]
    listed = me(user)
    assert [entry["task_id"] for entry in listed["orchestrators"]] == ids
    assert listed["orchestrator"] == listed["orchestrators"][0]
    assert rows(world.hub, "SELECT count(*) FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id) == [(3,)]
    # the table of 0053 names the newest one for the previous hub code (migration 0088_hosted_orchestrator_tasks)
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator WHERE user_id = %s", user.id) == [
        (ids[0],)
    ]
    # closing the newest leaves the two others; the next newest becomes `orchestrator`
    assert user.browser.post(f"/v1/tasks/{ids[0]}/close", json={}).status_code == 200
    listed = me(user)
    assert [entry["task_id"] for entry in listed["orchestrators"]] == ids[1:]
    assert listed["orchestrator"]["task_id"] == ids[1]
    assert rows(world.hub, "SELECT count(*) FROM hub.task WHERE id = ANY(%s::uuid[]) AND state = 'closed'", ids) == [
        (1,)
    ]
    # every task keeps its row, the closed one too (its profile stays fixed)
    with world.hub.pool.connection() as connection:
        assert all(hosted.is_hosted_task(connection, uuid.UUID(task)) for task in ids)
    # another user sees none of them
    other = world.user()
    world.private_org(other)
    assert me(other) == {"orchestrator": None, "orchestrators": []}


def test_the_list_names_at_most_the_newest_listed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    user = world.user()
    draft = world.private_org(user)
    monkeypatch.setattr(hosted, "LISTED", 2)
    sent = created(world, user, draft, 2)
    assert "truncated" not in me(user)  # exactly LISTED: complete
    sent += created(world, user, draft, 1)
    listed = me(user)
    assert [entry["task_id"] for entry in listed["orchestrators"]] == [sent[2]["task_id"], sent[1]["task_id"]]
    assert listed["truncated"] is True


def test_each_new_one_gets_the_smallest_number_no_open_one_holds(world: World) -> None:
    """ADR-432 section 7: "Orchestrator", "Orchestrator 2", ... - the numbers of the user's open hosted orchestrators;
    a closed one's number is free again; another user counts on their own."""
    user = world.user()
    draft = world.private_org(user)

    def numbers() -> dict[str, int]:
        return {entry["task_id"]: entry["number"] for entry in me(user)["orchestrators"]}

    sent = [item["task_id"] for item in created(world, user, draft, 3)]
    assert numbers() == {sent[0]: 1, sent[1]: 2, sent[2]: 3}
    assert user.browser.post(f"/v1/tasks/{sent[1]}/close", json={}).status_code == 200
    fourth = created(world, user, draft, 1)[0]["task_id"]
    assert numbers() == {sent[0]: 1, sent[2]: 3, fourth: 2}
    fifth = created(world, user, draft, 1)[0]["task_id"]
    assert numbers()[fifth] == 4
    for task in (sent[0], sent[2], fourth, fifth):
        assert user.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert numbers() == {}
    created(world, user, draft, 1)
    assert list(numbers().values()) == [1]
    other = world.user()
    other_draft = world.private_org(other)
    created(world, other, other_draft, 1)
    assert [entry["number"] for entry in me(other)["orchestrators"]] == [1]


def test_a_hosted_orchestrator_of_the_previous_hub_code_counts_and_is_taken_over(world: World) -> None:
    """Migration 0088_hosted_orchestrator_tasks is additive:
    a hosted orchestrator the previous hub code created during the rollout is only in the
    table of 0053. It is listed with the number it will get, its profile stays fixed, and the user's next creation takes
    it over with that number."""
    user = world.user()
    draft = world.private_org(user)
    first, second = (item["task_id"] for item in created(world, user, draft, 2))
    # the second as the previous hub code wrote it: only the table of 0053 names it
    execute(world.hub, "DELETE FROM hub.hosted_orchestrator_task WHERE task_id = %s", second)
    assert [(entry["task_id"], entry["number"]) for entry in me(user)["orchestrators"]] == [(second, 2), (first, 1)]
    response = user.browser.put(f"/v1/tasks/{second}/agent-profile", json={"profile": "development"})
    refused(response, 403, "forbidden", "orchestrator")
    assert user.browser.post(f"/v1/tasks/{first}/close", json={}).status_code == 200
    assert [(entry["task_id"], entry["number"]) for entry in me(user)["orchestrators"]] == [(second, 1)]
    third = created(world, user, draft, 1)[0]["task_id"]
    assert rows(
        world.hub,
        "SELECT task_id::text, number FROM hub.hosted_orchestrator_task WHERE task_id <> %s ORDER BY number",
        first,
    ) == [(second, 1), (third, 2)]
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator WHERE user_id = %s", user.id) == [
        (third,)
    ]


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


def test_a_suspend_keeps_the_hosted_orchestrator_and_stopped_ends_it(world: World, fleet: Fleet) -> None:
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
    assert (row["state"], row["revoked_reason"]) == ("revoked", "session_ended")
    found = me(scene.user)["orchestrator"]["agent"]
    assert (found["agent_id"], found["state"]) == (str(agent.agent_id), "closed")


FORBIDDEN_WRITES = [
    ("POST", "/v1/orgs/{org}/log"),  # members, workgroups, devices
    ("POST", "/v1/events"),  # whiteboards, profiles
    ("PUT", "/v1/me/credentials/{kind}"),  # credentials
    ("POST", "/v1/device-requests"),  # GitHub through the device, mail checks
    ("PUT", "/v1/tasks/{task}/agent-profile"),
    ("DELETE", "/v1/me/agents"),
    ("POST", "/v1/community/messages"),
]


def test_the_hosted_agent_passes_only_the_orchestration_routes() -> None:
    """ADR-320 section 3: writes only to capture tasks and manage sessions; reads and the agent's own routes stay."""
    for method, path in sorted(ORCHESTRATION_WRITES):
        assert agent_allowed(method, path, "browser", "active", orchestrator=True)
    assert agent_allowed("GET", "/v1/tasks/{task}", "browser", "active", orchestrator=True)
    assert agent_allowed("HEAD", "/v1/tasks/{task}", "browser", "active", orchestrator=True)
    assert agent_allowed("POST", "/v1/agent/identity", "agent", "active", orchestrator=True)
    for method, path in FORBIDDEN_WRITES:
        assert not agent_allowed(method, path, "browser", "active", orchestrator=True)
        assert agent_allowed(method, path, "browser", "active")  # every other agent as before


def test_the_hosted_agent_is_refused_every_other_write_at_the_hub(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    assert client.get("/v1/me/orchestrator").status_code == 200
    refused(client.delete("/v1/me/agents"), 403, "forbidden")
    refused(client.post(f"/v1/orgs/{scene.draft.id}/log", json={}, extensions=NOT_CONTRACT), 403, "forbidden")
    # an orchestration route passes the gate (its handler then judges the body)
    answer = client.post(f"/v1/sessions/{scene.session}/control", json={"action": "x"}, extensions=NOT_CONTRACT)
    assert answer.status_code != 403, answer.text
    # the working modes of a task pass the gate as well (E-49); the mode routes then judge as for every session agent
    # (ADR-098 section 3), never with the gate's `forbidden`
    switches: tuple[tuple[str, dict[str, Any]], ...] = (("PUT", {"json": {}}), ("DELETE", {}))
    for method, payload in switches:
        switched = client.request(method, f"/v1/tasks/{scene.task}/modes/test", extensions=NOT_CONTRACT, **payload)
        assert switched.json().get("error") != "forbidden", (method, switched.text)
    assert agent_row(scene.hub, agent.agent_id)["state"] == "active"  # type: ignore[index]
    # a main orchestrator of an ordinary session keeps every route of its user
    plain = build(world, fleet)
    other = orchestrator_of(plain)
    assert other.client(plain.hub).delete("/v1/me/agents").status_code == 200


def test_the_hosted_agent_keeps_its_limit_after_a_newer_hosted_task(world: World, fleet: Fleet) -> None:
    """The limit comes from the profile of the agent's own task, which never changes, not from the rows of the hosted
    orchestrators (`hosted_rows.ROWS`), of which `hub.hosted_orchestrator` names the newest task: the agent of the
    closed task's session, still active while that session stops, keeps it."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    client = agent.client(scene.hub)
    assert client.post(f"/v1/tasks/{scene.task}/close", json={}).status_code == 200
    newer = body(scene.draft, scene.user)
    assert create(scene.user, newer).status_code == 200
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator") == [(newer["task_id"],)]
    assert rows(world.hub, "SELECT state FROM hub.session WHERE id = %s", scene.session) == [("stopping",)]
    assert agent_row(scene.hub, agent.agent_id)["state"] == "active"  # type: ignore[index]
    refused(client.delete("/v1/me/agents"), 403, "forbidden")
    refused(client.post(f"/v1/orgs/{scene.draft.id}/log", json={}, extensions=NOT_CONTRACT), 403, "forbidden")
    # the old task's profile stays as it is: the person gets the lock, the agent already the limit of its routes
    for profile in ("development", None):
        answer = scene.user.browser.put(f"/v1/tasks/{scene.task}/agent-profile", json={"profile": profile})
        refused(answer, 403, "forbidden", "orchestrator")
        refused(client.put(f"/v1/tasks/{scene.task}/agent-profile", json={"profile": profile}), 403, "forbidden")
    # an ordinary task never gets the built-in profile by a change, so its agent keeps every route of its user
    plain = build(world, fleet)
    other = orchestrator_of(plain)
    given = plain.user.browser.put(f"/v1/tasks/{plain.task}/agent-profile", json={"profile": ORCHESTRATOR})
    refused(given, 403, "forbidden", "orchestrator")
    assert rows(world.hub, "SELECT agent_profile FROM hub.task WHERE id = %s", plain.task) == [(None,)]
    assert other.client(plain.hub).delete("/v1/me/agents").status_code == 200


def test_closing_one_hosted_orchestrator_leaves_the_others(world: World, fleet: Fleet) -> None:
    """ADR-432 section 7: two hosted orchestrators of one user on the same device; closing the second one's task leaves
    the first one's agent active and the first one listed."""
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    world.hub.clock.advance(1)
    second, second_session = insert_session(world.hub, scene.draft, scene.user, scene.device)
    execute(
        world.hub,
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 2)",
        second,
        scene.user.id,
        world.hub.clock(),
    )
    listed = me(scene.user)["orchestrators"]
    assert [(entry["task_id"], entry["session"]["session_id"]) for entry in listed] == [
        (second, second_session),
        (scene.task, scene.session),
    ]
    assert (listed[0]["agent"], listed[1]["agent"]["state"]) == (None, "active")
    response = scene.user.browser.post(f"/v1/tasks/{second}/close", json={})
    assert response.status_code == 200, response.text
    assert [entry["task_id"] for entry in me(scene.user)["orchestrators"]] == [scene.task]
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
    # a closed one leaves the list (ADR-432 section 7): the page lists only the open ones
    assert user_closes(scene) == {"orchestrator": None, "orchestrators": []}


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
    assert hosted.status(hosted.Facts("closed", None, now), now).phase == "closed"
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
