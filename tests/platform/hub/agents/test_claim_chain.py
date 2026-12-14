"""U-HUB-agents x U-RUN-orchestrator (ADR-320 section 4): the hub and the runner speak the claim's protocol with each
other, not only with their own doubles. The hub's real answers drive the runner's real code and the runner's real
outbox bodies go into the hub's real push route:

- the runner's measure (`moves.step`, its outbox item `orchestrator_claim` checked by the runner's own outbox) is
  pushed to `POST /v1/device/outbox`; the hub's `GET /v1/device/state` answer (checked against its contract) is fed to
  the runner's reconcile step, whose `restore` puts the state into the new VM; the hub's status follows to `running`;
- a runner of before this change (its steps without `restore`) takes the same answer without failing and does nothing
  with the item. The hub lists `restore` only for a claim the session's own device reported missing, which such a
  runner never reports, so it is never even sent one in practice.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_cli.pg import create_database, drop_database
from agent_runner.orchestrator import moves, reconcile, work
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orchestrator.env import install
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sessions import records
from agent_runner.store.migrate import migrate
from tests.platform.hub.agents.test_hosted import hosted_scene, status_of
from tests.platform.hub.agents.test_orchestrator import Scene, orchestrator_of
from tests.platform.hub.conftest import TEST_POSTGRES, HubHarness, contracts_registry
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.runner.orchestrator.kit import ORG, OTHER_VM, TASK, VM, WG, Kit, kit

Json = dict[str, Any]


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


@pytest.fixture
def runner_dsn() -> Any:
    admin = os.environ[TEST_POSTGRES]
    name = "t_chain_" + uuid.uuid4().hex[:12]
    dsn = create_database(admin, name)
    assert migrate(dsn).status == "applied"
    yield dsn
    drop_database(admin, name)


class Wire:
    """The two sides: the hub's device client of the scene's session and the runner's kit."""

    def __init__(self, scene: Scene, runner: Kit) -> None:
        self.scene = scene
        self.runner = runner
        self.pushed = 0

    def push(self) -> list[Json]:
        """Every outbox item the runner wrote since the last push, sent to the hub's push route; their results."""
        items = []
        for kind, body in self.runner.outbox.items[self.pushed :]:
            self.pushed += 1
            items.append({"origin_seq": self.pushed, "item_kind": kind, "body": body})
        if not items:
            return []
        self.scene.hub.clock.advance(0.3)
        response = self.scene.fleet.client(self.scene.device).post("/v1/device/outbox", json={"items": items})
        assert response.status_code == 200, response.text
        return list(response.json()["results"])

    def desired(self) -> Json:
        """The hub's device state for the session's device, checked against its contract."""
        response = self.scene.fleet.client(self.scene.device).get("/v1/device/state")
        assert response.status_code == 200, response.text
        found: Json = response.json()
        contracts_registry().validate("api/device-state.response.json", found)
        return found

    async def reconcile(self, desired: Json) -> None:
        context = SimpleNamespace()
        install(context, self.runner.env)
        await reconcile.step(cast(Any, SimpleNamespace(desired=desired, context=context)))


async def _runner_session(k: Kit, scene: Scene, pairing: str) -> None:
    """The hub's session on the runner: idle on `VM`, its orchestrator handed over, the owner's credential key here."""
    await k.add_vm()
    await k.add_vm(OTHER_VM)
    async with k.env.sessions.transaction() as conn:
        await records.insert(
            conn,
            session_id=scene.session,
            task_id=TASK,
            org_id=ORG,
            wg_id=WG,
            parent_id=None,
            depth=0,
            owner_id=scene.user.id,
            created_at=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
        )
        await records.update(conn, scene.session, state="idle", vm_id=VM)
        await orchestrator_store.register(conn, scene.session, pairing, k.env.now())
        await orchestrator_store.handed_over(conn, scene.session, k.env.now())
        await store_scope_key(conn, k.env.sessions.storage_key, ("cred", scene.user.id, 1), bytes(32), source="wrap")
    k.guest.pairing_id = pairing
    k.guest.claimed_on = {VM}


def test_the_hub_and_the_runner_restore_a_missing_claim_together(world: World, fleet: Fleet, runner_dsn: str) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    pairing = str(agent.agent_id)

    async def body() -> None:
        async with kit(runner_dsn) as k:
            wire = Wire(scene, k)
            await _runner_session(k, scene, pairing)
            await wire.reconcile(wire.desired())
            assert [result["status"] for result in wire.push()] == ["ok"]
            assert status_of(scene)["phase"] == "running"
            # the session runs on a new VM: the runner measures the claim missing, the hub says so
            async with k.env.sessions.transaction() as conn:
                await records.update(conn, scene.session, vm_id=OTHER_VM)
            await wire.reconcile(wire.desired())
            assert [result["status"] for result in wire.push()] == ["ok"]
            reconnecting = status_of(scene)
            assert (reconnecting["phase"], reconnecting["reason"]) == ("connecting", "claim_missing")
            # the hub's real answer carries the order; the runner's reconcile carries it out
            desired = wire.desired()
            assert desired["orchestrators"] == [{"session_id": scene.session, "step": "restore", "pairing_id": pairing}]
            await wire.reconcile(desired)
            assert k.guest.of("import") == [(scene.session, {"pairing_id": pairing, "files": {"agent.key": "a2V5"}})]
            assert [result["status"] for result in wire.push()] == ["ok"]
            assert status_of(scene)["phase"] == "running"
            assert wire.desired()["orchestrators"] == []

    asyncio.run(body())


def test_a_runner_without_the_restore_step_takes_the_order_without_failing(
    world: World, fleet: Fleet, runner_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = hosted_scene(world, fleet)
    agent = orchestrator_of(scene)
    pairing = str(agent.agent_id)

    async def body() -> None:
        async with kit(runner_dsn) as k:
            wire = Wire(scene, k)
            await _runner_session(k, scene, pairing)
            await wire.reconcile(wire.desired())
            async with k.env.sessions.transaction() as conn:
                await records.update(conn, scene.session, vm_id=OTHER_VM)
            await wire.reconcile(wire.desired())
            wire.push()
            desired = wire.desired()
            assert [item["step"] for item in desired["orchestrators"]] == ["restore"]
            # the steps of the runner of before this change: an unknown step is left out, nothing fails
            monkeypatch.setattr(work, "STEPS", ("keys", "handover", "revoked"))
            assert work.work_items(desired) == []
            calls = len(k.guest.calls)
            await wire.reconcile({**desired, "orchestrators": desired["orchestrators"]})
            assert k.guest.of("import") == []
            assert [name for name, _ in k.guest.calls[calls:]] == ["export"]  # only its own measure ran
            assert moves.ITEM in {kind for kind, _ in k.outbox.items}

    asyncio.run(body())
