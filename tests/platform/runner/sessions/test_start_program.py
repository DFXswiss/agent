"""U-RUN-sessions (ADR-1027 owner decision 6): the program a task is pinned to reaches the guest on every start and
resume - the hub names it in `sessions[].agent_program` of `GET /v1/device/state`, the runner reads it into `Desired`
and names it in the guest's `POST /v1/sessions` (`program_fields`; left out for the first program, the guest's absent);
a guest that cannot run it refuses with `combination_unavailable`, which ends the session with that reason - nothing
runs another program."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import access
from agent_runner.prompts.resume import Resumer, desired_of
from agent_runner.reconcile import wire as reconcile_wire
from agent_runner.sessions import desired as desired_module
from agent_runner.sessions import failure
from agent_runner.sessions.desired import Program, program_fields
from agent_runner.sessions.start import Starter, refusal_reason
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.kind_cases import each_kind

from ..prompts.kit import run as run_prompts
from ..prompts.kit import setup
from ..reconcile.rig import Rig, standard_world
from .kit import CLAUDE, desired, kit, session_id, wire

CODEX = "codex-app-server"
CHANGE = "SECOND-PROGRAM-TERMINAL"
DECIDED = Program(
    model_id="gpt-5.2-codex", models_allowed=(("gpt-5.2-codex", 400_000),), permitted_kinds=(), disabled_tools=()
)
"""The hub's decision for the second program (rule E-76): its allow-list, which its own access needs."""


@pytest.fixture
def own_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second program runs on the owner's own record of its family (owner decision of 2026-12-14, its direct
    path; `model.ordered._program_own`): the record opens - its storage is not what these tests are about."""

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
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


def test_the_list_reads_the_guest_change_and_refuses_a_malformed_one() -> None:
    entry = wire(program_desired(guest_change=CHANGE))
    assert desired_module.parse(entry).guest_change == CHANGE
    plain = wire(program_desired())
    assert "guest_change" not in plain
    assert desired_module.parse(plain).guest_change is None
    for bad in ("", 7):
        with pytest.raises(reconcile_wire.ResponseInvalid):
            desired_module.parse({**plain, "guest_change": bad})


async def _golden(env: Any, *changes: str) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(changes),))


@pytest.mark.parametrize("program", ["first", "second"])
def test_a_session_starts_only_in_a_vm_whose_guest_holds_the_change_the_hub_named(
    rig: Rig, own_access: None, program: str
) -> None:
    """The hub names the guest change of a window of the second program (`guest_change`): the workgroup's VMs without it
    are left out, and a VM made from a golden without it fails the start visibly, before its guest is asked for the
    session. An entry that names none - every session of the first program - takes any VM."""
    entry = desired if program == "first" else program_desired
    named = {} if program == "first" else {"guest_change": CHANGE}

    async def body(env: Any) -> None:
        found = await kit(env)
        starter = Starter(found.session_env)
        assert (await starter.start(entry(1))).started  # an ordinary session: no change is asked for
        first = (await found.stored(session_id(1))).vm_id
        assert "avoid" not in found.vms.calls[-1]
        report = await starter.start(entry(2, **named))
        if program == "first":
            assert (report.started, (await found.stored(session_id(2))).vm_id) == (True, first)
            return
        assert found.vms.calls[-1]["avoid"] == [first]
        assert (report.started, report.reason) == (False, "combination_unavailable")
        assert found.guest.names().count("create_session") == 1  # the first session's alone
        assert (await found.transitions(session_id(2)))[-1] == ("failed", "combination_unavailable")
        statuses = [item for header, item in await found.pushed_events() if header["kind"] == "session.status"]
        [failed] = [item for item in statuses if item["state"] == "failed"]
        assert failed["details"] == failure.change_details(CHANGE)
        await _golden(env, CHANGE)
        assert (await starter.start(entry(3, **named))).started
        assert "avoid" not in found.vms.calls[-1]

    run(rig, body)


def test_a_window_is_set_up_again_only_in_a_vm_that_holds_its_change(rig: Rig, own_access: None) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        await _golden(env, CHANGE)
        starter = Starter(found.session_env)
        window = program_desired(1, guest_change=CHANGE)
        assert (await starter.start(window)).started
        old = (await found.stored(session_id(1))).vm_id
        assert await starter.restart(await found.stored(session_id(1)), window)
        moved = (await found.stored(session_id(1))).vm_id
        assert moved != old
        # the device's golden lost the change (a rollback): neither the other VM nor a new one can run it
        await _golden(env)
        assert not await starter.restart(await found.stored(session_id(1)), window)
        assert found.vms.calls[-1]["avoid"] == [moved, old]
        assert f"start_restart_failed session_id={session_id(1)} code=combination_unavailable" in "\n".join(found.lines)

    run(rig, body)


def test_the_details_of_a_missing_guest_change_stay_within_the_bound() -> None:
    assert failure.change_details(CHANGE) == {
        "step": "vm",
        "guest_change": CHANGE,
        "cause": f"The device's VMs cannot run this session yet: their guest lacks the change {CHANGE}.",
    }
    for value in failure.change_details("C" * 300).values():
        assert len(str(value)) <= failure.TEXT_MAX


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


def test_a_window_resumes_only_in_a_vm_whose_guest_holds_its_change(rig: Rig, own_access: None) -> None:
    """A resume that moves places the session anew: it leaves out the VMs without the window's guest change and never
    wakes it in a new one without its terminal, as a start does."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        senv = pk.kit.session_env
        there = (await pk.vm()).id  # the workgroup's other VM, whose guest lacks the change

        async def window(n: int, vm_id: str | None) -> str:
            sid = await pk.add_session(n, state="suspended", vm_id=vm_id)
            before = dict(senv.desired or {})
            others = [item for item in before.get("sessions", []) if item.get("session_id") != sid]
            entry = wire(program_desired(n, state="suspended", guest_change=CHANGE))
            senv.desired = {**before, "sessions": [*others, entry]}
            return sid

        moved = await window(1, "vm-0000ffff")  # its own VM is gone
        assert await Resumer(senv).resume(await pk.session(moved)) == "combination_unavailable"
        assert pk.kit.vms.calls[-1]["avoid"] == [there]
        assert "create_session" not in pk.guest.names()
        assert (await pk.session(moved)).state == "failed"
        assert (await pk.kit.transitions(moved))[-1] == ("failed", "combination_unavailable")
        await _golden(env, CHANGE)
        kept = await window(2, None)
        await Resumer(senv).resume(await pk.session(kept))
        assert "avoid" not in pk.kit.vms.calls[-1]
        assert pk.guest.names().count("create_session") == 1

    run_prompts(rig, body)


@each_kind()
@pytest.mark.parametrize("recorded", [True, False])
def test_a_session_reports_the_version_of_the_program_it_runs(
    rig: Rig, own_access: None, subscription_kind: str, *, recorded: bool
) -> None:
    """The head of a session shows the program it runs with that program's version of the golden image, never another
    program's; a golden built before the versions of the further programs were kept names none for them."""
    program = BY_KIND[subscription_kind].program
    versions = {CODEX: "0.200.1"} if recorded else {}
    wanted = CLAUDE if program == "claude-code" else versions.get(program)

    async def body(env: Any) -> None:
        found = await kit(env)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET program_versions = %s", (Jsonb(versions),))
        entry = program_desired() if program == CODEX else desired()
        assert (await Starter(found.session_env).start(entry)).started
        bodies = await found.of_kind("session_transition")
        assert {item.get("agent_version") for item in bodies[2:]} == {wanted}

    run(rig, body)


def default_model(program: str, **fields: Any) -> Any:
    """A session of `program` on the owner's own API key that the hub lists without a model: the program's default."""
    if program == "claude-code":
        return desired(1, model_access_pref="api_key", **fields)
    decided = Program(None, DECIDED.models_allowed, (), ())
    return desired(1, model_access_pref="api_key", agent_program=program, program=decided, **fields)


def told(env: Any, *, resets: bool) -> None:
    """The device state of a hub that takes null in a `session_transition`, or of an older one that names nothing."""
    env.sync.take({"transition_resets": True} if resets else {})


@each_kind()
@pytest.mark.parametrize("resets", [True, False], ids=["a hub that takes null", "an older hub"])
def test_a_start_on_the_default_model_reports_null_only_to_a_hub_that_takes_it(
    rig: Rig, own_access: None, subscription_kind: str, *, resets: bool
) -> None:
    """The transitions before the model step name neither the model nor the version: not known yet, so unchanged. After
    it the runner knows that there is no model, and no version of a program the golden image names none for."""
    program = BY_KIND[subscription_kind].program

    async def body(env: Any) -> None:
        found = await kit(env)
        told(env, resets=resets)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET program_versions = %s", (Jsonb({}),))
        assert (await Starter(found.session_env).start(default_model(program))).started
        bodies = await found.of_kind("session_transition")
        assert all(not {"model_id", "agent_version"} & set(item) for item in bodies[:2])
        version = {"agent_version": CLAUDE} if program == "claude-code" else {"agent_version": None} if resets else {}
        wanted = {**version, **({"model_id": None} if resets else {})}
        assert len(bodies) > 2
        for item in bodies[2:]:
            assert {name: item[name] for name in ("agent_version", "model_id") if name in item} == wanted

    run(rig, body)


@each_kind()
@pytest.mark.parametrize("resets", [True, False], ids=["a hub that takes null", "an older hub"])
def test_a_resume_to_the_default_model_takes_the_former_model_back_at_the_hub(
    rig: Rig, own_access: None, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, *, resets: bool
) -> None:
    """A suspended session whose model its provider retired resumes on its program's default: the hub is told that the
    session has no model any more; an older hub, which refuses null, gets no field and keeps the former model."""
    program = BY_KIND[subscription_kind].program

    async def present(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(access, "record_present", present)

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        assert (await pk.session(sid)).model_id is not None
        senv = pk.kit.session_env
        senv.desired = {**(senv.desired or {}), "sessions": [wire(default_model(program, state="suspended"))]}
        told(env, resets=resets)
        assert await Resumer(senv).resume(await pk.session(sid)) == "resumed"
        assert (await pk.session(sid)).model_id is None
        await pk.journal(sid, state="idle")
        last = (await pk.kit.of_kind("session_transition"))[-1]
        assert (last["model_access"], last.get("model_id", "left out")) == ("api_key", None if resets else "left out")

    run_prompts(rig, body)
