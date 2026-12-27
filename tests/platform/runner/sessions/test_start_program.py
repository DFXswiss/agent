"""U-RUN-sessions (ADR-1027 owner decision 6): the program a task is pinned to reaches the guest on every start and
resume - the hub names it in `sessions[].agent_program` of `GET /v1/device/state`, the runner reads it into `Desired`
and names it in the guest's `POST /v1/sessions` (`program_fields`; left out for the first program, the guest's absent);
a guest that cannot run it refuses with `combination_unavailable`, which ends the session with that reason - nothing
runs another program."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import access
from agent_runner.prompts.resume import Resumer, desired_of
from agent_runner.reconcile import wire as reconcile_wire
from agent_runner.sessions import desired as desired_module
from agent_runner.sessions.desired import Program, program_fields
from agent_runner.sessions.start import Starter, refusal_reason

from ..prompts.kit import run as run_prompts
from ..prompts.kit import setup
from ..reconcile.rig import Rig, standard_world
from .kit import desired, kit, wire

CODEX = "codex-app-server"
DECIDED = Program(
    model_id="gpt-5.2-codex", models_allowed=(("gpt-5.2-codex", 400_000),), permitted_kinds=(), disabled_tools=()
)
"""The hub's decision for the second program (rule E-76): its allow-list, which its own access needs."""


@pytest.fixture
def own_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second program runs on the owner's own record of its family (owner decision of 2026-12-14, its direct
    path; `model.ordered._program_own`): the record opens - its storage is not what these tests are about."""

    async def opened(_env: Any, _owner: str, _kind: str, _record: str | None) -> access.Opened:
        return access.Opened("test-program-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)


def program_desired(n: int = 1, **fields: Any) -> Any:
    """A session pinned to the second program on its own API key, as the hub orders it."""
    return desired(n, agent_program=CODEX, program=DECIDED, model_access_pref="api_key", **fields)


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


def test_the_list_reads_the_program_and_refuses_an_unknown_one() -> None:
    entry = wire(desired(agent_program=CODEX))
    assert entry["agent_program"] == CODEX
    assert desired_module.parse(entry).agent_program == CODEX
    plain = wire(desired())
    assert "agent_program" not in plain
    assert desired_module.parse(plain).agent_program is None
    for bad in ("other", "", 7):
        with pytest.raises(reconcile_wire.ResponseInvalid):
            desired_module.parse({**plain, "agent_program": bad})


def test_the_guest_request_names_every_program_but_the_first() -> None:
    assert program_fields(desired(agent_program=CODEX)) == {"agent_program": CODEX}
    assert program_fields(desired(agent_program="antigravity-cli")) == {"agent_program": "antigravity-cli"}
    assert program_fields(desired(agent_program="claude-code")) == {}  # a golden before ADR-1027 starts it as before
    assert program_fields(desired()) == {}


def test_a_start_names_the_pinned_program_to_the_guest(rig: Rig, own_access: None) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        report = await Starter(found.session_env).start(program_desired())
        assert report.started
        [request] = [value for name, value in found.guest.calls if name == "create_session"]
        assert request["agent_program"] == CODEX

    run(rig, body)


def test_a_start_of_the_first_program_leaves_the_field_out(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        assert (await Starter(found.session_env).start(desired(agent_program="claude-code"))).started
        [request] = [value for name, value in found.guest.calls if name == "create_session"]
        assert "agent_program" not in request

    run(rig, body)


def test_a_guest_that_cannot_run_the_program_ends_the_start_with_combination_unavailable(
    rig: Rig, own_access: None
) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.fail["create_session"] = GuestRefused(
            "sessions", 409, "combination_unavailable", cause="device_runtime"
        )
        report = await Starter(found.session_env).start(program_desired())
        assert (report.started, report.reason) == (False, "combination_unavailable")
        assert found.guest.names().count("create_session") == 1  # never sent again without the program

    run(rig, body)


def test_the_refusal_reason_of_the_guest() -> None:
    assert refusal_reason(GuestRefused("sessions", 409, "combination_unavailable")) == "combination_unavailable"
    assert refusal_reason(GuestRefused("sessions", 409, "id_conflict")) == "sandbox_failed"
    assert refusal_reason(GuestUnreachable("sessions")) == "sandbox_failed"


def test_a_resume_names_the_pinned_program_and_ends_on_its_refusal(rig: Rig, own_access: None) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        senv = pk.kit.session_env
        before = dict(senv.desired or {})
        listed = [item for item in before.get("sessions", []) if item.get("session_id") != sid]
        # the hub lists the session pinned to the program, with its decision (rule E-76) and the program's own access
        entry = wire(program_desired(1, state="suspended"))
        senv.desired = {**before, "sessions": [*listed, entry]}
        assert desired_of(senv, await pk.session(sid)).agent_program == CODEX
        pk.guest.fail["create_session"] = GuestRefused(
            "sessions", 409, "combination_unavailable", cause="device_runtime"
        )
        assert await Resumer(senv).resume(await pk.session(sid)) == "combination_unavailable"
        [request] = [value for name, value in pk.guest.calls if name == "create_session"]
        assert request["agent_program"] == CODEX
        assert (await pk.session(sid)).state == "failed"

    run_prompts(rig, body)
