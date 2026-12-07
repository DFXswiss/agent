"""U-HUB-agents (acceptance 1: one hosted orchestrator per user is a product rule of the hosted offer only, ADR-320).

- Two concurrent `POST /v1/tasks` with `orchestrator: true` of one user, on two connections and threads through the
  real path: exactly one succeeds, the other is `409 id_conflict`, one row in `hub.hosted_orchestrator`.
- The rule lives only in `hosted.check_new` and its table: a user with a hosted orchestrator still creates ordinary
  tasks and still asks for an orchestrator pairing of another of its sessions by hand (ADR-082) without a refusal of
  the hosted rule; beside its claimed hosted orchestrator it pairs, confirms and claims two more orchestrators of
  ordinary tasks by hand and holds three active ones (any number of orchestrators per user, ADR-432), while
  `hub.hosted_orchestrator` keeps its one row and a second hosted one is still refused.
- Structurally, the only code that refuses a second hosted orchestrator is `hosted.check_new`, called only by the task
  creation.
- `agents.scope.ORCHESTRATION_WRITES` is pinned: the Telegram channel adds no write of the hosted orchestrator's agent.
"""

from __future__ import annotations

import ast
import threading
import time
from pathlib import Path
from typing import Any

import psycopg
import pytest

import agent_hub
from agent_hub.agents import store
from agent_hub.agents.scope import ORCHESTRATION_WRITES, agent_allowed
from tests.platform.hub.agents.own import confirm_body, submitted
from tests.platform.hub.agents.support import rows
from tests.platform.hub.agents.test_hosted import body, create, hosted_scene
from tests.platform.hub.agents.test_orchestrator import Scene, confirm, hand_over, insert_session, refused, register
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World

WAIT_SECONDS = 30


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


def waiting(holder: psycopg.Connection[Any]) -> int:
    """The lock waits of other backends of the test database."""
    found = holder.execute(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
        " WHERE NOT l.granted AND a.datname = current_database() AND l.pid <> pg_backend_pid()"
    ).fetchone()
    return int(found[0]) if found is not None else 0


def test_two_concurrent_creations_of_one_user_store_exactly_one(world: World, migrated_db: HubDatabase) -> None:
    user = world.user()
    draft = world.private_org(user)
    sent = [body(draft, user), body(draft, user)]
    outcomes: list[tuple[int, Any]] = []

    def post(item: dict[str, Any]) -> None:
        response = create(user, item)
        outcomes.append((response.status_code, response.json()))

    threads = [threading.Thread(target=post, args=(item,)) for item in sent]
    # the user's lock is held until both requests wait inside the hub, so both are in flight before either decides
    with psycopg.connect(migrated_db.writer_url) as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (store.PAIRING_LOCK, user.id))
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + WAIT_SECONDS
        while waiting(holder) < len(threads):
            assert time.monotonic() < deadline, "both creations wait inside the hub"
            time.sleep(0.05)
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive()
    assert sorted(status for status, _ in outcomes) == [200, 409]
    [(_, lost)] = [item for item in outcomes if item[0] == 409]
    assert lost["error"] == "id_conflict"
    [(_, won)] = [item for item in outcomes if item[0] == 200]
    assert rows(world.hub, "SELECT user_id::text, task_id::text FROM hub.hosted_orchestrator") == [
        (user.id, won["task"]["task_id"])
    ]
    assert rows(world.hub, "SELECT count(*) FROM hub.audit WHERE action = 'task.create'") == [(1,)]


def test_the_rule_binds_only_the_hosted_offer(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    # an ordinary task of the same user, in the same private organization
    plain = {key: value for key, value in body(scene.draft, scene.user).items() if key != "orchestrator"}
    response = create(scene.user, plain)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["task_id"] == plain["task_id"]
    # a pairing of another of its sessions by hand (ADR-082)
    _task, session = insert_session(world.hub, scene.draft, scene.user, scene.device)
    asked = scene.user.browser.post(f"/v1/sessions/{session}/orchestrator", json={})
    assert asked.status_code == 200, asked.text
    assert asked.json()["available"] is True
    # the hosted orchestrator stays the one it was, and a second hosted one is still refused
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator") == [(scene.task,)]
    refused(create(scene.user, body(scene.draft, scene.user)), 409, "id_conflict")


def _claimed(scene: Scene, *, gen: int, gesture: bool) -> str:
    """Pair, confirm, hand over and claim an orchestrator of the scene's session through the routes; `gesture`: the
    pairing-tagged login of an ordinary session (ADR-082), else the browser session of the hosted one (ADR-320)."""
    agent = register(scene)
    if gesture:
        confirmed = confirm(scene, agent, gen=gen)
    else:
        confirmed = confirm_body(scene.hub, agent, scene.user, [scene.draft], gen=gen)
        response = scene.user.browser.post("/v1/me/agents", json=confirmed.body)
        assert response.status_code == 200, response.text
        submitted(scene.draft)
    hand_over(scene, agent, confirmed.secret)
    claimed = agent.client(scene.hub).post("/v1/agent/claim", json=confirmed.claim_body)
    assert claimed.status_code == 200, claimed.text
    return str(agent.agent_id)


def test_beside_the_hosted_one_a_user_holds_several_orchestrators_made_by_hand(world: World, fleet: Fleet) -> None:
    scene = hosted_scene(world, fleet)
    hosted_agent = _claimed(scene, gen=1, gesture=False)
    made: list[str] = []
    for gen in (2, 3):
        device = world.device("platform")
        task, session = insert_session(world.hub, scene.draft, scene.user, device)
        ordinary = Scene(world, fleet, scene.user, scene.draft, device, task, session)
        made.append(_claimed(ordinary, gen=gen, gesture=True))
    active = rows(
        world.hub, "SELECT id::text FROM hub.agent WHERE user_id = %s AND state = 'active' ORDER BY id", scene.user.id
    )
    assert active == sorted((agent,) for agent in [hosted_agent, *made])
    # the hosted rule saw none of them: one hosted orchestrator, the first one, and a second hosted one is refused
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator") == [(scene.task,)]
    refused(create(scene.user, body(scene.draft, scene.user)), 409, "id_conflict")
    assert rows(world.hub, "SELECT count(*) FROM hub.hosted_orchestrator") == [(1,)]


def test_the_hosted_rule_keeps_its_own_table(world: World) -> None:
    """The hosted rule adds no index to `hub.agent` (no unique index on the user alone, ADR-432) and
    `hub.hosted_orchestrator` keeps one row per user and per task."""
    per_user = rows(
        world.hub,
        "SELECT indexrelid::regclass::text FROM pg_index WHERE indrelid = 'hub.agent'::regclass AND indisunique"
        " AND indkey::text = (SELECT attnum::text FROM pg_attribute WHERE attrelid = 'hub.agent'::regclass"
        " AND attname = 'user_id')",
    )
    assert per_user == []
    unique = rows(
        world.hub,
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
        " WHERE i.indrelid = 'hub.hosted_orchestrator'::regclass AND i.indisunique ORDER BY a.attname",
    )
    assert unique == [("task_id",), ("user_id",)]


def _called(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        if isinstance(node.func, ast.Name):
            return node.func.id
    return None


def test_only_check_new_refuses_a_second_hosted_orchestrator() -> None:
    root = Path(agent_hub.__file__).parent
    refusing: set[str] = set()
    callers: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        module = ".".join(("agent_hub", *path.relative_to(root).with_suffix("").parts))
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                source = ast.get_source_segment(text, node) or ""
                if "hosted_orchestrator" in source and '"id_conflict"' in source:
                    refusing.add(f"{module}.{node.name}")
            if _called(node) == "check_new":
                callers.add(module)
    assert refusing == {"agent_hub.agents.hosted.check_new"}
    assert callers == {"agent_hub.tasks.service"}


def test_the_orchestration_writes_are_pinned() -> None:
    assert frozenset(ORCHESTRATION_WRITES) == {
        ("POST", "/v1/tasks"),
        ("POST", "/v1/tasks/{task}/prompts"),
        ("POST", "/v1/tasks/{task}/prompts/{event}/withdraw"),
        ("POST", "/v1/tasks/{task}/close"),
        ("POST", "/v1/sessions/{session}/control"),
        ("PUT", "/v1/tasks/{task}/modes/{mode}"),
        ("DELETE", "/v1/tasks/{task}/modes/{mode}"),
    }
    # the Telegram routes: no write of the hosted orchestrator's agent; its read stays open like every read
    assert not agent_allowed("PUT", "/v1/device/telegram/{owner}", "device", "active", orchestrator=True)
    assert not agent_allowed("PUT", "/v1/me/credentials/{kind}", "browser", "active", orchestrator=True)
    assert not agent_allowed("POST", "/v1/device-requests", "browser", "active", orchestrator=True)
    assert agent_allowed("GET", "/v1/me/telegram", "browser", "active", orchestrator=True)
