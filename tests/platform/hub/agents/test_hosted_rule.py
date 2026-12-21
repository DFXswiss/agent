"""U-HUB-agents (acceptance 1: a user has exactly one hosted orchestrator, ADR-320 and ADR-763, next to any number of
orchestrators made by hand, ADR-432; the Telegram channel of ADR-706 adds no limit).

- Two concurrent `POST /v1/tasks` with `orchestrator: true` of one user, on two connections and threads through the
  real path: serialised by the user's lock, one succeeds with the number 1 in `hub.hosted_orchestrator_task`, the
  other is `409 orchestrator_unavailable` with reason `exists` (ADR-763), and the table of `0053_hosted_orchestrator`
  names the one.
- A user with a hosted orchestrator still creates ordinary tasks and asks for an orchestrator pairing of another of its
  sessions by hand (ADR-082), but no second hosted orchestrator; beside its claimed hosted orchestrator it pairs,
  confirms and claims two more orchestrators of ordinary tasks by hand and holds three active ones.
- Structurally, no code refuses a hosted orchestrator with `id_conflict` (the refusal is `orchestrator_unavailable`),
  and `hosted.check_new` is called only by the task creation.
- `agents.scope.ORCHESTRATOR_EXCEPTIONS` is pinned (ADR-1528 section 3): the hosted orchestrator's agent calls every
  route of its user but the passkey, the account's security, the person's approvals and the laptop bridge, and every
  exception names a route the hub serves.
"""

from __future__ import annotations

import ast
import threading
import time
import uuid
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

import psycopg
import pytest

import agent_hub
from agent_hub.agents import store
from agent_hub.agents.scope import ORCHESTRATOR_EXCEPTIONS, agent_allowed, session_paired
from agent_hub.auth.keys import Principal
from tests.platform.hub.agents.own import confirm_body, submitted
from tests.platform.hub.agents.support import rows
from tests.platform.hub.agents.test_hosted import body, create, hosted_scene
from tests.platform.hub.agents.test_orchestrator import Scene, confirm, hand_over, insert_session, register
from tests.platform.hub.agents.test_scope import routes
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


def test_two_concurrent_creations_of_one_user_store_one(world: World, migrated_db: HubDatabase) -> None:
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
    refusal = next(answer for status, answer in outcomes if status == 409)
    assert (refusal["error"], refusal["detail"]) == ("orchestrator_unavailable", {"reason": "exists"})
    stored = rows(
        world.hub, "SELECT task_id::text, number FROM hub.hosted_orchestrator_task WHERE user_id = %s", user.id
    )
    assert len(stored) == 1
    [(task, number)] = stored
    assert task in {item["task_id"] for item in sent}
    assert number == 1
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator WHERE user_id = %s", user.id) == [(task,)]
    assert rows(world.hub, "SELECT count(*) FROM hub.audit WHERE action = 'task.create'") == [(1,)]


def test_a_hosted_orchestrator_limits_nothing_else(world: World, fleet: Fleet) -> None:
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
    # but no second hosted orchestrator (ADR-763)
    further = create(scene.user, body(scene.draft, scene.user))
    assert further.status_code == 409, further.text
    assert further.json()["detail"] == {"reason": "exists"}
    ordered = "SELECT task_id::text FROM hub.hosted_orchestrator_task WHERE user_id = %s ORDER BY number"
    assert rows(world.hub, ordered, scene.user.id) == [(scene.task,)]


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
    # the orchestrators made by hand are no hosted ones
    assert rows(world.hub, "SELECT task_id::text FROM hub.hosted_orchestrator_task") == [(scene.task,)]


def test_the_hosted_rows_add_no_limit_to_agents(world: World) -> None:
    """No unique index on the user alone in `hub.agent` (ADR-432); `hub.hosted_orchestrator_task` holds one row per
    task and one hosted orchestrator per user (ADR-763, the index of `0097_hosted_orchestrator_one_per_user`); the
    table of `0053_hosted_orchestrator` keeps one row per user (the newest) and per task."""

    def unique(table: str) -> list[tuple[Any, ...]]:
        return rows(
            world.hub,
            "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid"
            " AND a.attnum = ANY(i.indkey) WHERE i.indrelid = %s::regclass AND i.indisunique ORDER BY a.attname",
            table,
        )

    per_user = rows(
        world.hub,
        "SELECT indexrelid::regclass::text FROM pg_index WHERE indrelid = 'hub.agent'::regclass AND indisunique"
        " AND indkey::text = (SELECT attnum::text FROM pg_attribute WHERE attrelid = 'hub.agent'::regclass"
        " AND attname = 'user_id')",
    )
    assert per_user == []
    assert unique("hub.hosted_orchestrator_task") == [("task_id",), ("user_id",)]
    assert unique("hub.hosted_orchestrator") == [("task_id",), ("user_id",)]


def _called(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        if isinstance(node.func, ast.Name):
            return node.func.id
    return None


def test_no_id_conflict_refuses_a_hosted_orchestrator() -> None:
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
    assert refusing == set()
    assert callers == {"agent_hub.tasks.service"}


def test_the_orchestrator_exceptions_are_pinned() -> None:
    """ADR-1528 section 3: the only routes the hosted orchestrator's agent may not call beyond every agent's
    `EXCEPTIONS` - the passkey, the account's security and the person's approvals; the laptop bridge's handler refuses
    a session's agent itself (`hostbridge.service.require_personal`), so its routes are no entry."""
    assert frozenset(ORCHESTRATOR_EXCEPTIONS) == {
        ("POST", "/v1/me/agents"),
        ("DELETE", "/v1/me/agents"),
        ("DELETE", "/v1/me/agents/{agent_id}"),
        ("DELETE", "/v1/passkeys/{credential_id}"),
        ("POST", "/v1/me/approval-passkeys/register/begin"),
        ("POST", "/v1/me/approval-passkeys/register/finish"),
        ("DELETE", "/v1/me/approval-passkeys/{credential_id}"),
        ("POST", "/v1/workgroups/{wg}/deploy-targets"),
        ("POST", "/v1/deploy-targets/{id}/signatures"),
        ("PUT", "/v1/me/bundles/{slot}"),
        ("POST", "/v1/me/credentials/rotate"),
        ("PUT", "/v1/vault/items/{id}/confirmations/{operation}"),
        ("PUT", "/v1/vault/items/{id}/vm/sessions/{session}"),
        ("PUT", "/v1/vault/items/{id}/vm"),
        ("PUT", "/v1/vault/items/{id}/send"),
        ("PUT", "/v1/mailboxes/{id}/write"),
        ("POST", "/v1/sessions/{session}/orchestrator"),
        ("POST", "/v1/agent-pairings/{pairing_id}/orchestrator-handover"),
    }
    assert all(reason.strip() for reason in ORCHESTRATOR_EXCEPTIONS.values())
    for method, path in ORCHESTRATOR_EXCEPTIONS:
        assert not agent_allowed(method, path, "browser", "active", in_session=True)
    # the device's routes stay closed to every agent; its user's routes are open to it
    assert not agent_allowed("PUT", "/v1/device/tasks/{task}/monitor/runs/{run}", "device", "active", in_session=True)
    assert not agent_allowed("PUT", "/v1/device/telegram/{owner}", "device", "active", in_session=True)
    for method, path in (
        ("GET", "/v1/monitors"),
        ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
        ("PUT", "/v1/me/credentials/{kind}"),
        ("POST", "/v1/device-requests"),
        ("GET", "/v1/me/telegram"),
    ):
        assert agent_allowed(method, path, "browser", "active", in_session=True), (method, path)


def test_the_orchestrator_passes_every_route_of_its_user_but_the_exceptions(hub: HubHarness) -> None:
    """ADR-1528: on every registered route the hosted orchestrator's agent is admitted exactly when every other agent of
    its user is, apart from `ORCHESTRATOR_EXCEPTIONS`; a misspelt exception would refuse nothing, so each names a route
    the hub serves with the class `browser`."""
    found = routes(hub)
    registered = {(method, path): spec.auth for method, path, spec in found}
    for key in ORCHESTRATOR_EXCEPTIONS:
        assert registered.get(key) == "browser", key
    writes = 0
    for method, path, spec in found:
        plain = agent_allowed(method, path, spec.auth, "active")
        hosted = agent_allowed(method, path, spec.auth, "active", in_session=True)
        assert hosted == (plain and (method, path) not in ORCHESTRATOR_EXCEPTIONS), (method, path)
        writes += hosted and method != "GET"
    assert writes > 100


def test_every_agent_paired_to_a_session_gets_the_exceptions() -> None:
    """ADR-1528 section 2: the hosted orchestrator and a main orchestrator made from a session (`in_session`) are both
    paired to a session, an agent of the person outside one is not, and a browser session never."""

    def principal(kind: Literal["agent", "session"], **marks: object) -> Principal:
        return Principal(kind, "k", uuid.uuid4(), "user", MappingProxyType(marks))

    assert session_paired(principal("agent", orchestrator=True, in_session=True))
    assert session_paired(principal("agent", orchestrator=False, in_session=True))
    assert not session_paired(principal("agent", orchestrator=False, in_session=False))
    assert not session_paired(principal("agent"))
    assert not session_paired(principal("session", orchestrator=True, in_session=True))
