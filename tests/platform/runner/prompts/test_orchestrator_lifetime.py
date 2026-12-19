"""U-RUN-prompts (ADR-320 section 4, change of 2026-12-19; `agent_runner.sessions.lifetime`): every resume of the hosted
orchestrator's main session - on its own VM after a pause, on a new VM after the golden switch - asks its guest for a
unit without a lifetime, and only that session and only a guest with the change `ORCHESTRATOR-LIFETIME` get it.

Real: the store, the inbox, the `Deliverer` with its resume and the orchestrator area; doubles: the VM manager and the
guest of `test_orchestrator_moved`. Every request is checked against `contracts/guest/`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_guest.schema import SchemaSet
from agent_runner.orchestrator import moves
from agent_runner.sessions import lifetime
from agent_runner.vm import records as vm_records

from ..reconcile.rig import Rig
from .kit import PKit, run, setup
from .test_orchestrator_moved import OrchestratorGuest, _orchestrator, _web_prompt

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
EIGHT_HOURS = 8 * 3600


async def golden_changes(env: Any, *names: str) -> None:
    """The guest of the kit's golden has exactly the changes `names`."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(names),))


def creates(pk: PKit) -> list[dict[str, Any]]:
    found = [value for name, value in pk.guest.calls if name == "create_session"]
    for request in found:
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
    return found


def test_the_resume_after_the_golden_switch_has_no_lifetime(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        await golden_changes(env, lifetime.LIFETIME.name)
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        old = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        assert await pk.deliverer.pause([sid]) == {sid: True}
        await vm_records.update(env.pool, old, state="deleted")
        assert isinstance(pk.guest, OrchestratorGuest)
        pk.guest.claimed = False
        await _web_prompt(env, pk, sid, 1, "Was läuft gerade?")
        assert (await pk.session(sid)).vm_id != old
        [request] = creates(pk)
        assert request["limits"]["runtime_unbounded"] is True
        assert request["limits"]["runtime_max_sec"] == EIGHT_HOURS  # a turn keeps its bound

    run(rig, body)


def test_the_resume_on_its_own_vm_has_no_lifetime(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        await golden_changes(env, lifetime.LIFETIME.name)
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        vm = (await pk.vm()).id
        assert await moves.step(orch) == ["saved"]
        assert await pk.deliverer.pause([sid]) == {sid: True}
        await _web_prompt(env, pk, sid, 1, "Bist du noch da?")
        assert (await pk.session(sid)).vm_id == vm
        [request] = creates(pk)
        assert request["limits"]["runtime_unbounded"] is True

    run(rig, body)


def test_an_older_guest_keeps_the_runtime_and_the_runner_logs_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, guest=OrchestratorGuest(), idle_seconds=3600)
        await golden_changes(env)  # a golden without the change: its contract refuses the field
        sid = await pk.add_session(state="idle")
        orch = await _orchestrator(env, pk, sid)
        assert await moves.step(orch) == ["saved"]
        assert await pk.deliverer.pause([sid]) == {sid: True}
        await _web_prompt(env, pk, sid, 1, "Bist du noch da?")
        [request] = creates(pk)
        assert "runtime_unbounded" not in request["limits"]
        assert request["limits"]["runtime_max_sec"] == EIGHT_HOURS
        assert any(line.startswith(f"lifetime_unsupported session_id={sid}") for line in pk.lines)

    run(rig, body)


def test_a_main_session_the_hub_does_not_mark_keeps_its_runtime(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)
        await golden_changes(env, lifetime.LIFETIME.name)
        sid = await pk.add_session(state="idle")
        assert await pk.deliverer.pause([sid]) == {sid: True}
        await _web_prompt(env, pk, sid, 1, "Weiter.")
        [request] = creates(pk)
        assert "runtime_unbounded" not in request["limits"]
        assert request["limits"]["runtime_max_sec"] == EIGHT_HOURS
        assert not any(line.startswith("lifetime_unsupported") for line in pk.lines)

    run(rig, body)
