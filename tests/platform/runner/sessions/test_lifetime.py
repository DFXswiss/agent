"""U-RUN-sessions (ADR-320 section 4, change of 2026-12-19; `agent_runner.sessions.lifetime`): which start asks its
guest for a unit without a lifetime.

Only a main session the hub marks `orchestrator_kept` (the user's hosted orchestrator), and only on a guest with the
change `ORCHESTRATOR-LIFETIME` - already at its first start, before any pairing; every other main session, every child,
a mark of another value and an older guest keep the main sessions' limits. Real store and starter of the kit, fake
guest and VMs; every request is checked against `contracts/guest/`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.sessions import harness, lifetime
from agent_runner.sessions.start import Starter

from ..reconcile.rig import Rig, standard_world
from .kit import desired, kit, session_id, wire

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
MAIN = harness.MAIN_LIMITS.body()


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


def listed(n: int = 1, **mark: Any) -> dict[str, Any]:
    """The hub's entry of session `n` with the fields `mark` (`orchestrator_kept`)."""
    return {**wire(desired(n)), **mark}


async def golden_changes(env: Any, *names: str) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(names),))


def created(found: Any) -> dict[str, Any]:
    request: dict[str, Any] = next(value for name, value in found.guest.calls if name == "create_session")
    assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
    return request


def test_the_first_start_of_the_hosted_orchestrator_has_no_lifetime(rig: Rig) -> None:
    """The start of the hosted orchestrator's session, before any pairing (no orchestrator record on the device)."""

    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(orchestrator_kept=True)]})
        await golden_changes(env, lifetime.LIFETIME.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == {**MAIN, "runtime_unbounded": True}

    run(rig, body)


@pytest.mark.parametrize(
    "mark",
    [{}, {"orchestrator_kept": False}, {"orchestrator_kept": "true"}, {"orchestrator_kept": 1}],
)
def test_a_main_session_without_the_hubs_mark_keeps_its_runtime(rig: Rig, mark: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(**mark)]})
        await golden_changes(env, lifetime.LIFETIME.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == MAIN
        assert not any("lifetime_unsupported" in line for line in found.lines)

    run(rig, body)


def test_the_mark_of_another_session_does_not_count(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(2, orchestrator_kept=True)]})
        await golden_changes(env, lifetime.LIFETIME.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == MAIN

    run(rig, body)


def test_an_older_guest_gets_the_runtime_and_the_start_succeeds(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(orchestrator_kept=True)]})
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == MAIN
        assert f"runner.session lifetime_unsupported session_id={session_id()} vm_id=vm-00000001" in found.lines

    run(rig, body)


def test_the_hubs_order_to_rest_at_the_lifetime_reaches_a_current_guest(rig: Rig) -> None:
    """Task 01a29fc0: the hub orders `rest_at_limit` for a main session; a guest with the change `RUNTIME-LIMIT-RESTS`
    gets it in the start's limits and an older one does not (its contract refuses the field), with a line."""

    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(rest_at_limit=True)]})
        await golden_changes(env, lifetime.RESTS.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == {**MAIN, "rest_at_limit": True}

    run(rig, body)


def test_an_older_guest_gets_no_order_to_rest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(rest_at_limit=True)]})
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["limits"] == MAIN
        assert f"runner.session rest_at_limit_unsupported session_id={session_id()} vm_id=vm-00000001" in found.lines

    run(rig, body)


def test_the_order_to_rest_is_only_the_hubs_true_for_a_main_session() -> None:
    sid = session_id()

    def entry(value: Any) -> dict[str, Any]:
        return {"sessions": [{"session_id": sid, "depth": 0, "rest_at_limit": value}]}

    assert asyncio.run(lifetime.limits(Env(entry(True)), sid, 0, None)) == {**MAIN, "rest_at_limit": True}
    assert asyncio.run(lifetime.limits(Env(entry(True)), sid, 1, None)) == MAIN  # a child, whatever its entry says
    for other in (False, "true", 1, None):
        assert asyncio.run(lifetime.limits(Env(entry(other)), sid, 0, None)) == MAIN
    both = {"sessions": [{"session_id": sid, "orchestrator_kept": True, "rest_at_limit": True}]}
    assert asyncio.run(lifetime.limits(Env(both), sid, 0, None)) == {
        **MAIN,
        "rest_at_limit": True,
        "runtime_unbounded": True,
    }


@dataclass
class Env:
    desired: dict[str, Any] | None
    db: Any = None
    lines: list[str] = field(default_factory=list)

    def line(self, text: str) -> None:
        self.lines.append(text)


def test_a_child_or_no_device_state_never_gets_it() -> None:
    """Without a VM the guest counts as current (a new VM is cloned from the current golden), so only the mark and the
    depth decide here."""
    sid = session_id()
    marked = {"sessions": [{"session_id": sid, "depth": 0, "orchestrator_kept": True}]}
    assert asyncio.run(lifetime.limits(Env(marked), sid, 0, None)) == {**MAIN, "runtime_unbounded": True}
    assert asyncio.run(lifetime.limits(Env(marked), sid, 1, None)) == MAIN  # a child, whatever its entry says
    assert asyncio.run(lifetime.limits(Env(None), sid, 0, None)) == MAIN
    assert asyncio.run(lifetime.limits(Env({"sessions": None}), sid, 0, None)) == MAIN
    # an entry that is no object is read past, the session's own entry still counts
    after_junk = {"sessions": ["junk", *marked["sessions"]]}
    assert asyncio.run(lifetime.limits(Env(after_junk), sid, 0, None)) == {**MAIN, "runtime_unbounded": True}
    assert MAIN["runtime_max_sec"] == 8 * 3600  # every other main session keeps 8 h


def test_the_marked_ids_are_read_in_one_pass_as_kept_reads_them() -> None:
    """`marked_ids` gives exactly the sessions whose `entry` is `kept`, from one pass over the list: only the JSON
    `true`, an item that is no object or names no session skipped, the first entry of a session counting."""
    ids = [session_id(n) for n in range(1, 8)]
    desired = {
        "sessions": [
            "junk",
            None,
            {"orchestrator_kept": True},  # no session
            {"session_id": 7, "orchestrator_kept": True},  # no session ID text
            {"session_id": ids[0], "orchestrator_kept": True},
            {"session_id": ids[1], "orchestrator_kept": False},
            {"session_id": ids[2], "orchestrator_kept": "true"},
            {"session_id": ids[3], "orchestrator_kept": 1},
            {"session_id": ids[4]},
            {"session_id": ids[5]},  # its first entry counts, not the later one
            {"session_id": ids[5], "orchestrator_kept": True},
            {"session_id": ids[6], "depth": 1, "orchestrator_kept": True},  # the caller's depth decides
        ]
    }
    found = lifetime.marked_ids(desired)
    assert found == {ids[0], ids[6]}
    assert found == {sid for sid in ids if lifetime.kept(lifetime.entry(desired, sid))}
    assert lifetime.marked_ids(None) == frozenset()
    assert lifetime.marked_ids({}) == frozenset()
    assert lifetime.marked_ids({"sessions": None}) == frozenset()
