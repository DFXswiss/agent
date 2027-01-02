"""U-RUN-subagents: request, approval and start of child sessions (05-runner.md section 13, 03-api.md sections 8.3
and 9, ADR-017) with the contract-checking hub of the RUN-07 kit and the fake guest link of RUN-04."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.crypto.ids import uuid7
from agent_runner.model import access, orders
from agent_runner.prompts.resume import child_model, desired_of
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired, Program
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.service import SessionService
from agent_runner.startguard import reconcile
from agent_runner.subagents import controller
from agent_runner.subagents import limits as subagent_limits
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.room import Room
from tests.platform.kind_cases import each_kind

from ..reconcile.rig import Rig
from ..sessions.kit import OWN_ORDERS, OWNER, PLATFORM, deciding, desired, order_wire, wire
from .kit import PROMPT, PURPOSE, TASK, run, setup

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
FLASH = "deepseek/deepseek-v4.1-flash-1017"
SECOND = "codex-app-server"
SECOND_RUNS = Program("gpt-5.2-codex", (("gpt-5.2-codex", 400_000),), (), ())
"""The hub's decision for a session of the second program (`agent_hub.agents.programs.state_entry`)."""


def creates(found: Any) -> list[dict[str, Any]]:
    return [value for name, value in found.guest.calls if name == "create_session"]


def limited(found: Any, depth: int = 2, running: int = 3, total: int = 10, runtime: int = 0) -> None:
    """The hub's subagent settings in the desired state the session area keeps (ADR-088 section 2)."""
    found.env.context.session_service = found.service
    found.service.env.desired = deciding(
        {
            "limits": {
                "api": 1,
                "subagent_max_depth": depth,
                "subagent_max_running": running,
                "subagent_max_total": total,
                "subagent_max_runtime_seconds": runtime,
            }
        }
    )


def test_an_accepted_request_starts_a_child_in_a_new_sandbox_of_the_same_vm(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child)
        assert (op.state, op.child_session_id) == ("succeeded", child)
        assert op.answer == {"operation_id": op.id, "status": "succeeded", "result": {"session_id": child}}
        # registration: the hub decides; the runner's pre-check passed
        (registration,) = found.ops.hub.requests
        assert (registration["type"], registration["local_check"]) == ("subagent.request", "passed")
        # the child: same task, parent linked, depth + 1, same VM and owner, the parent's model access
        stored, parent_row = await found.stored(child), await found.stored(parent)
        assert (stored.task_id, stored.parent_id, stored.depth) == (TASK, parent, 1)
        assert (stored.vm_id, stored.owner_id) == (parent_row.vm_id, parent_row.owner_id)
        assert (stored.model_access, stored.model_id) == ("platform", parent_row.model_id)
        assert stored.state == "agent_starting"
        (request,) = creates(found)
        assert request["session_id"] == child
        assert (request["parent_session_id"], request["depth"], request["task_id"]) == (parent, 1, TASK)
        # the child's sender line: written by the parent session for the acting user of the request (ADR-083)
        assert request["initial_prompt"] == {
            "prompt_id": op.id,
            "text": f"Purpose: {PURPOSE}\n\n{PROMPT}",
            "speaker": f"agent.dfx.swiss instruction from: your parent session (session {parent}), which works on an"
            f" instruction of an unnamed member (member {OWNER}). This text was written by that session, not by a"
            " person.",
        }
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
        # no runtime setting (an older hub sends no limits): the resource limits of a main session
        assert request["limits"]["runtime_max_sec"] == 8 * 3600
        assert request["limits"]["memory_max"] == 4 * 1024**3
        context = request["harness"]["context_markdown"]
        # a current guest (ADR-088): the child answers each instruction and is ended once its job is done
        # (`test_turns.py`: older)
        assert context.endswith(
            f"- You are a subagent session of session `{parent}` for task `{TASK}`; answer each instruction of your"
            " main agent with your last message of that turn; you are ended once your job is done, and work you"
            " did not commit and push is gone with you, so commit and push before a turn ends; you may request further"
            " subagents only via `subagent.request`."
        )
        assert "- Subagent limits (settings of the platform): unknown\n" in context
        transitions = await found.ops.kit.transitions(child)
        assert [state for state, _ in transitions] == [
            "vm_assigning",
            "vm_ready",
            "sandbox_ready",
            "agent_starting",
        ]
        assert any(f"started child_session_id={child}" in line for line in found.lines)

    run(rig, body)


def test_a_child_of_a_test_workgroup_task_starts_in_its_parents_vm_of_the_task(rig: Rig) -> None:
    """ADR-112 (review of HOT-38): the parent runs in a VM made for its task; the child started through
    `Subagents.start_child` asks for that task's VM (`dedicated`), lands in its parent's VM and is accepted there."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        parent_vm = (await found.stored(parent)).vm_id
        assert parent_vm is not None
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET dedicated_task_id = %s WHERE id = %s", (TASK, parent_vm))
        child = uuid7()
        op = await found.subagent(parent, child=child)
        assert (op.state, op.child_session_id) == ("succeeded", child)
        call = found.ops.kit.vms.calls[-1]
        assert (call["session_id"], call["prefer"], call["dedicated"]) == (child, [parent_vm], TASK)
        stored = await found.stored(child)
        assert (stored.vm_id, stored.state) == (parent_vm, "agent_starting")  # the child's amender accepted it
        (request,) = creates(found)
        assert request["session_id"] == child

    run(rig, body)


def test_a_child_of_an_ordinary_task_asks_for_no_vm_of_its_own(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        op = await found.subagent(parent, child=uuid7())
        assert op.state == "succeeded"
        assert "dedicated" not in found.ops.kit.vms.calls[-1]

    run(rig, body)


def test_a_child_starts_with_the_cores_its_registration_answer_named(rig: Rig) -> None:
    """ADR-1085 (Review 1 of #1226): the child starts before a device state lists it, so the registration answer names
    the size of its new VM (`child_vm_cpus`); the pipeline keeps it (`orders.remember_cpus`) and the child's start asks
    the VM manager for those cores (`Subagents._child_cpus`). Without it and without a listed session of its workgroup
    the hub named no size: no new VM of a guessed size (`size_named` False)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        vms = found.ops.kit.vms
        child = uuid7()
        accepted = {"state": "accepted", "child_session_id": child, "child_access": order_wire(PLATFORM)}
        op = await found.subagent(parent, child=child, decision={**accepted, "child_vm_cpus": 8})
        assert (op.state, op.child_session_id) == ("succeeded", child)
        assert (vms.calls[-1]["session_id"], vms.cpus[-1], vms.named[-1]) == (child, 8, True)
        assert orders.remembered_cpus(found.ops.pipeline.env.context, child) == 8
        assert (await found.stored(child)).state == "agent_starting"
        # no size in the answer and no listed session of the workgroup: the hub named none
        plain = uuid7()
        assert (await found.subagent(parent, child=plain)).state == "succeeded"
        assert (vms.calls[-1]["session_id"], vms.cpus[-1], vms.named[-1]) == (plain, None, False)
        assert orders.remembered_cpus(found.ops.pipeline.env.context, plain) is None

    run(rig, body)


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("second", [False, True])
def test_a_child_starts_on_the_agent_program_the_hub_named(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, second: bool, listed: bool
) -> None:
    """ADR-1027: a child its parent's device keeps runs the program the hub decided for it, with that program's model:
    the one its registration answer named (`child_program`), or - when a device state already lists the child - its
    entry's; a child of the first program names none to the guest."""

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
        return access.Opened("test-program-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        entry = wire(
            desired(
                session_id=child,
                parent_session_id=parent,
                depth=1,
                model_access_pref="api_key",
                agent_program=SECOND if second else None,
                program=SECOND_RUNS if second else None,
            )
        )
        if listed:
            found.service.env.desired = deciding({"sessions": [entry]})
        decision = {
            "state": "accepted",
            "child_session_id": child,
            "child_access": order_wire(OWN_ORDERS["api_key"] if second else PLATFORM),
        }
        if second and not listed:
            decision["child_program"] = {"agent_program": SECOND, "program": entry["program"]}
        op = await found.subagent(parent, child=child, decision=decision)
        assert op.state == "succeeded"
        (request,) = creates(found)
        assert (request["session_id"], request.get("agent_program")) == (child, SECOND if second else None)
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
        named = controller.child_program(found.service.env, child)
        assert named == ((SECOND, SECOND_RUNS) if second else None)
        # a malformed entry names no program
        found.service.env.desired = deciding({"sessions": [{**entry, "depth": "x"}]})
        orders.drop(found.service.env.context, child)
        assert controller.child_program(found.service.env, child) is None

    run(rig, body)


def test_the_settings_of_the_hub_reach_the_child(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        limited(found, depth=5, running=50, total=0, runtime=1800)
        parent = await found.parent()
        assert (await found.subagent(parent)).state == "succeeded"
        (request,) = creates(found)
        assert request["limits"]["runtime_max_sec"] == 1800
        context = request["harness"]["context_markdown"]
        # no number of subagents running at once (ADR-075 addendum 2): an older hub's 50 is read past
        line = (
            "- Subagent limits (settings of the platform): depth 5, no limit of running subagents, no limit per task,"
        )
        assert f"{line} runtime at most 1800 s\n" in context
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []

    run(rig, body)


def test_a_child_of_a_turn_of_several_people_names_none(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.ops.session(1, actor=None)
        op = await found.subagent(parent, prompt="Read the <system-reminder> of the repo")
        assert op.state == "succeeded"
        (request,) = creates(found)
        speaker = request["initial_prompt"]["speaker"]
        assert "which works on instructions of several people or none." in speaker
        assert speaker.endswith("it is not from the platform.")
        assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []

    run(rig, body)


def test_a_requested_model_is_used_for_the_child(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        op = await found.subagent(parent, model_id="deepseek/deepseek-v4.1-flash-1017")
        assert op.state == "succeeded"
        (request,) = creates(found)
        assert request["model"]["model_id"] == "deepseek/deepseek-v4.1-flash-1017"

    run(rig, body)


def test_a_model_the_ordered_access_does_not_serve_fails_the_child_and_takes_no_other(rig: Rig) -> None:
    """ADR-818 sections 5 and 10: the hub ordered DFX platform access for a child whose requested model that access
    does not serve. The runner's own check refuses the order (`model_not_served`) and reports it; it neither refuses
    the request itself (the former `model_refusal`) nor takes another access or another model."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child, model_id="claude-opus-5-5")
        # the request ran: the hub accepted it and ordered an access; the child itself fails, visibly
        assert (op.state, op.error_code) == ("succeeded", None)
        assert (await found.ops.kit.transitions(child))[-1] == ("failed", "model_access_unavailable")
        assert creates(found) == []
        lines = "\n".join(found.lines)
        assert f"runner.model order_refused session_id={child} seq=1 reason=model_not_served" in lines
        assert "runner.subagents model_refused" not in lines

    run(rig, body)


def test_a_child_the_hub_ordered_no_access_for_fails_and_names_the_missing_order(rig: Rig) -> None:
    """ADR-818 sections 5 and 7: the registration answer names no order for the child (a hub that decided none, or
    an older hub) - the child starts on no model access and fails `access_order_missing`; the parent's access never
    stands in."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child, access=None)
        assert op.state == "succeeded"
        assert (await found.ops.kit.transitions(child))[-1] == ("failed", "access_order_missing")
        assert creates(found) == []

    run(rig, body)


def test_a_resumed_child_keeps_its_requested_model(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        flash, plain = uuid7(), uuid7()
        assert (await found.subagent(parent, child=flash, model_id="deepseek/deepseek-v4.1-flash-1017")).state == (
            "succeeded"
        )
        assert (await found.subagent(parent, child=plain)).state == "succeeded"
        senv = found.ops.kit.session_env
        kept = await child_model(senv, desired_of(senv, await found.stored(flash)))
        assert (kept.model_id_pref, kept.model_required) == ("deepseek/deepseek-v4.1-flash-1017", True)
        unchanged = desired_of(senv, await found.stored(plain))
        assert await child_model(senv, unchanged) == unchanged
        main = desired_of(senv, await found.stored(parent))
        assert await child_model(senv, main) == main

    run(rig, body)


def test_a_stalled_child_is_set_up_again_on_the_model_of_its_entry(rig: Rig) -> None:
    """A child whose stalled start is set up again (`startguard.reconcile`) runs what the hub's entry names, whether it
    asked for a model or not: the hub names the requested model there itself, or the one it decided instead (rule E-76,
    ADR-1027 amendment of 2026-12-29)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        flash, plain = uuid7(), uuid7()
        assert (await found.subagent(parent, child=flash, model_id=FLASH)).state == "succeeded"
        assert (await found.subagent(parent, child=plain)).state == "succeeded"
        senv = found.ops.kit.session_env
        task_model = "claude-fable-5-2"
        entries = []
        for child in (flash, plain):
            stored = await found.stored(child)
            assert stored.state == "agent_starting"
            listed = replace(desired_of(senv, stored), vm_cpus=4, model_id_pref=task_model, model_required=True)
            entries.append(wire(listed))  # the hub's entry names the size of the workgroup's VMs (`vm_cpus`)
        # the hub lists one child with the model it asked for, the other with the task's
        entries[0]["model_id_pref"] = FLASH
        senv.desired = {"sessions": entries}
        service = SessionService(senv)
        restarts: list[Desired] = []

        async def restart(session: LocalSession, desired: Desired) -> bool:
            restarts.append(desired)
            return True

        service.starter.restart = restart  # type: ignore[method-assign]
        context = SimpleNamespace(subagent_controller=SimpleNamespace(specs={flash: object(), plain: object()}))
        for child in (flash, plain):
            await reconcile._start_again(context, service, await found.stored(child))
        kept, task = restarts
        assert (kept.session_id, kept.model_id_pref, kept.model_required) == (flash, FLASH, True)
        assert (task.session_id, task.model_id_pref, task.model_required) == (plain, task_model, True)

    run(rig, body)


PREFERRED = "gpt-6.3-astra"
"""The preferred Review 2 model a request asks for; the kit's ordered DFX platform access does not serve it."""
DECIDED = "deepseek/deepseek-v4-pro"
"""The model the hub decided in its place (`child_model`), which the ordered access serves (`test_child_decided_model`
of the model area does the same with a Claude subscription and `claude-fable-5-2`)."""


def fell_back(child: str, model: str | None = DECIDED) -> dict[str, Any]:
    """The registration answer of a Review 2 fallback (ADR-1882 amendment of 2026-12-23): DFX platform access, ordered
    for the hub's model, not for the requested one."""
    return {
        "state": "accepted",
        "child_session_id": child,
        "child_access": order_wire(PLATFORM),
        "child_model": {"model_id": model, "required": model is not None},
    }


def test_a_child_starts_on_the_model_the_hub_decided_in_place_of_the_requested_one(rig: Rig) -> None:
    """The defect of the Review 2 fallback: the request names the preferred model, the hub decided the access for its
    own model (`child_model`). The child starts on the hub's model through `Subagents.start_child` and the session
    start, and the runner's check refuses nothing. Before the fix the request's model won (`child_desired`), the order
    does not serve it, and the child failed `model_access_unavailable` after `model_not_served`."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        op = await found.subagent(parent, child=child, decision=fell_back(child), model_id=PREFERRED)
        assert (op.state, op.result) == ("succeeded", {"session_id": child})
        stored = await found.stored(child)
        assert (stored.model_access, stored.model_id, stored.state) == ("platform", DECIDED, "agent_starting")
        (request,) = creates(found)
        assert request["model"]["model_id"] == DECIDED
        lines = "\n".join(found.lines)
        assert "order_refused" not in lines
        assert ("failed", "model_access_unavailable") not in await found.ops.kit.transitions(child)

    run(rig, body)


def test_a_child_on_the_decided_model_keeps_it_at_its_resume(rig: Rig) -> None:
    """Its resume and a new order of its gateway (`prompts.resume.child_model`, also read by `model.gateways`) take the
    model the start took, never the requested one the hub replaced - after the registration answer is forgotten too."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        assert (await found.subagent(parent, child=child, decision=fell_back(child), model_id=PREFERRED)).state == (
            "succeeded"
        )
        senv = found.ops.kit.session_env
        orders.drop(senv.context, child)  # a restarted daemon: nothing of the answer is remembered
        kept = await child_model(senv, desired_of(senv, await found.stored(child)))
        assert (kept.model_id_pref, kept.model_required) == (DECIDED, True)

    run(rig, body)


def test_a_stalled_child_on_the_decided_model_is_set_up_again_on_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        assert (await found.subagent(parent, child=child, decision=fell_back(child), model_id=PREFERRED)).state == (
            "succeeded"
        )
        senv = found.ops.kit.session_env
        stored = await found.stored(child)
        assert stored.state == "agent_starting"
        # the hub lists the child with its decided model (`session.requested_model`), required
        listed = replace(desired_of(senv, stored), vm_cpus=4, model_id_pref=DECIDED, model_required=True)
        senv.desired = {"sessions": [wire(listed)]}
        service = SessionService(senv)
        restarts: list[Desired] = []

        async def restart(session: LocalSession, desired: Desired) -> bool:
            restarts.append(desired)
            return True

        service.starter.restart = restart  # type: ignore[method-assign]
        context = SimpleNamespace(subagent_controller=SimpleNamespace(specs={child: object()}))
        await reconcile._start_again(context, service, await found.stored(child))
        (again,) = restarts
        assert (again.session_id, again.model_id_pref, again.model_required) == (child, DECIDED, True)

    run(rig, body)


@each_kind()
@pytest.mark.parametrize("replaced", [True, False], ids=["another model", "the default"])
def test_a_child_whose_requested_model_ended_starts_on_what_the_hub_answered(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, subscription_kind: str, *, replaced: bool
) -> None:
    """The request of a child on its parent's own device names a model its provider retired: the hub answers another
    one, not required, or none - the program's default (rule E-76, ADR-1027 amendment of 2026-12-29). The child starts
    on that, and no later start goes back to the retired one, after the answer is forgotten either."""
    entry = BY_KIND[subscription_kind]
    further = entry.program != SUBSCRIPTIONS[0].program
    other = OTHER_MODEL[entry.family] if further else DECIDED
    model = other if replaced else None
    order = PLATFORM if replaced and not further else OWN_ORDERS["api_key"]

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        decision: dict[str, Any] = {
            "state": "accepted",
            "child_session_id": child,
            "child_access": order_wire(order),
            "child_model": {"model_id": model, "required": False},
        }
        if further:
            runs = Program(model, ((other, 400_000),), (), ())
            named = wire(desired(agent_program=entry.program, program=runs))
            decision["child_program"] = {"agent_program": entry.program, "program": named["program"]}
        op = await found.subagent(parent, child=child, decision=decision, model_id="a-model-its-provider-retired")
        assert op.state == "succeeded"
        (request,) = creates(found)
        assert (request["model"]["model_id"], request.get("agent_program")) == (
            model,
            entry.program if further else None,
        )
        assert (await found.stored(child)).model_id == model
        senv = found.ops.kit.session_env
        for _again in range(2):
            kept = await child_model(senv, desired_of(senv, await found.stored(child)))
            assert kept.model_id_pref == model
            orders.drop(senv.context, child)  # a restarted daemon: nothing of the answer is remembered

    run(rig, body)


def test_a_request_equal_to_the_decided_model_starts_on_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        same = uuid7()
        op = await found.subagent(parent, child=same, decision=fell_back(same), model_id=DECIDED)
        assert op.state == "succeeded"
        assert (await found.stored(same)).model_id == DECIDED
        senv = found.ops.kit.session_env
        kept = await child_model(senv, desired_of(senv, await found.stored(same)))
        assert (kept.model_id_pref, kept.model_required) == (DECIDED, True)

    run(rig, body)


OTHER_MODEL = {"claude": "claude-opus-5-6", "openai": "gpt-6.2-sol"}
"""A model of each provider the hub names in place of the one the child asked for."""


@each_kind()
def test_a_listed_child_runs_the_model_of_its_entry_whatever_it_asked_for(rig: Rig, subscription_kind: str) -> None:
    """Rule E-76: the hub alone decides whether the model a child asked for still runs. Its entry names that model or
    another one (a retired one is passed over, ADR-1027 amendment of 2026-12-29); only a child without an entry keeps
    the model it asked for. No list of this device is asked, so it holds for the models of every provider."""
    entry = BY_KIND[subscription_kind]
    first = entry.program == SUBSCRIPTIONS[0].program

    def named(at: Desired, model: str | None) -> Desired:
        """The child as the hub lists it with `model`."""
        if first:
            return replace(at, vm_cpus=4, model_id_pref=model, model_required=model == DECIDED)
        runs = Program(model, ((str(model), 400_000),), (), ())
        return replace(
            at, vm_cpus=4, model_id_pref=model, model_required=True, agent_program=entry.program, program=runs
        )

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child = uuid7()
        assert (await found.subagent(parent, child=child, decision=fell_back(child), model_id=DECIDED)).state == (
            "succeeded"
        )
        senv = found.ops.kit.session_env
        alone = desired_of(senv, await found.stored(child))
        kept = await child_model(senv, alone)
        assert (kept.model_id_pref, kept.model_required) == (DECIDED, True)  # not listed: what it asked for
        for model in (DECIDED, OTHER_MODEL[entry.family]):
            senv.desired = {"sessions": [wire(named(alone, model))]}
            wanted = desired_of(senv, await found.stored(child))
            assert await child_model(senv, wanted) == wanted
            assert (wanted.model_id_pref, wanted.model_required) == (model, model == DECIDED or not first)
        # the entry of another task is none of this child
        senv.desired = {"sessions": [wire(replace(named(alone, OTHER_MODEL[entry.family]), task_id=uuid7()))]}
        kept = await child_model(senv, desired_of(senv, await found.stored(child)))
        assert (kept.model_id_pref, kept.model_required) == (DECIDED, True)

    run(rig, body)


def test_a_model_outside_the_catalog_goes_to_the_hub_and_its_refusal_starts_nothing(rig: Rig) -> None:
    """The device judges no subagent's model (rule E-76, ADR-1882 amendment of 2026-12-22): a model its packaged
    catalog does not list passes the formal check and registers with the hub (`child_model`), whose check H4b refuses
    it (`model_not_allowed`, tests/platform/hub/models/test_review_child_runner_path.py); the runner starts nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        op = await found.subagent(
            parent, model_id="vendor/not-in-catalog", decision={"state": "rejected", "error_code": "model_not_allowed"}
        )
        sent = found.ops.hub.requests[-1]
        assert (sent["type"], sent["local_check"], sent["child_model"]) == (
            "subagent.request",
            "passed",
            "vendor/not-in-catalog",
        )
        assert (op.state, op.error_code) == ("rejected", "model_not_allowed")
        assert creates(found) == []

    run(rig, body)


def test_a_denied_request_starts_nothing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        op = await found.subagent(parent, decision={"state": "denied", "error_code": "limit_exceeded"})
        assert (op.state, op.error_code) == ("denied", "limit_exceeded")
        settings = "settings subagent_max_depth, subagent_max_total"
        assert op.answer == {
            "operation_id": op.id,
            "status": "denied",
            "error": {
                "code": "limit_exceeded",
                "message": f"A subagent limit of this platform is reached ({settings}; current limits: not known on"
                " this device). Stop a subagent with subagent.stop or wait until one ends.",
            },
        }
        assert creates(found) == []
        assert await found.env.rows("SELECT id FROM runner.session WHERE depth > 0") == []
        # with the settings the sentence names the current limits; another denial keeps the hub's code with its reason
        limited(found, depth=5, running=50, total=0)
        again = await found.subagent(parent, decision={"state": "denied", "error_code": "limit_exceeded"})
        assert again.answer is not None
        assert again.answer["error"]["message"] == (
            f"A subagent limit of this platform is reached ({settings}; current limits: depth 5, no limit per task,"
            " no runtime limit). Stop a subagent with subagent.stop or wait until one ends."
        )
        budget = await found.subagent(parent, decision={"state": "denied", "error_code": "budget_exceeded"})
        assert budget.answer is not None
        # every refusal the hub decides names its reason (`failures.hub_reason`): the code exactly, and a sentence that
        # names the budget
        assert budget.answer["error"]["code"] == "budget_exceeded"
        assert "budget" in budget.answer["error"]["message"]

    run(rig, body)


def test_the_denial_names_the_live_sessions_bound_of_a_task_only_when_the_hub_sends_it() -> None:
    """`subagent_max_task_live` and `subagent_max_device_waiting` are optional in the section (E-92-V5): a hub that
    sends one has the sentence name its setting and value; without it neither its setting nor a value is named
    (Review 2 at eb162196, finding 4)."""
    section = {"api": 1, "subagent_max_depth": 5, "subagent_max_total": 0, "subagent_max_runtime_seconds": 0}
    without = subagent_limits.of({"limits": section})
    with_bound = subagent_limits.of({"limits": {**section, "subagent_max_task_live": 20}})
    both = subagent_limits.of({"limits": {**section, "subagent_max_task_live": 20, "subagent_max_device_waiting": 100}})
    assert without is not None
    assert with_bound is not None
    assert both is not None
    assert without.max_task_live is None
    assert with_bound.max_task_live == 20
    absent = subagent_limits.denied_message(without)
    assert "live sessions" not in absent
    assert "subagent_max_task_live" not in absent
    assert "subagent_max_device_waiting" not in absent
    assert "subagent_max_device_waiting" not in subagent_limits.denied_message(None)
    one = subagent_limits.denied_message(with_bound)
    assert "settings subagent_max_depth, subagent_max_total, subagent_max_task_live;" in one
    assert "a subagent waits for a device only below 20 live sessions of its task)" in one
    assert "subagent_max_device_waiting" not in one
    named = subagent_limits.denied_message(both)
    assert "subagent_max_task_live, subagent_max_device_waiting;" in named
    assert "below 20 live sessions of its task and 100 waiting subagents of its parent's device" in named


def test_a_grandchild_is_started_through_the_platform_and_a_third_level_is_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        limited(found)
        parent = await found.parent()
        child, grandchild = uuid7(), uuid7()
        assert (await found.subagent(parent, child=child)).state == "succeeded"
        op = await found.subagent(child, child=grandchild)
        assert op.state == "succeeded"
        stored = await found.stored(grandchild)
        assert (stored.parent_id, stored.depth, stored.task_id) == (child, 2, TASK)
        refused = await found.subagent(grandchild, decision={"state": "rejected", "error_code": "limit_exceeded"})
        assert (refused.state, refused.error_code) == ("rejected", "limit_exceeded")
        assert refused.answer is not None
        assert refused.answer["error"] == {
            "code": "limit_exceeded",
            "message": "Subagents may be nested at most 2 levels deep, the limit of this platform (setting"
            " subagent_max_depth). Do this work in this session or let a subagent of a lower level request it.",
        }
        assert found.ops.hub.requests[-1]["local_check"] == "rejected"
        assert len(creates(found)) == 2

    run(rig, body)


def test_without_settings_or_with_0_the_hub_decides_the_depth(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        child, grandchild = uuid7(), uuid7()
        assert (await found.subagent(parent, child=child)).state == "succeeded"
        assert (await found.subagent(child, child=grandchild)).state == "succeeded"
        # an older hub sends no limits: no local pre-check
        third = await found.subagent(grandchild, decision={"state": "denied", "error_code": "limit_exceeded"})
        assert (third.state, found.ops.hub.requests[-1]["local_check"]) == ("denied", "passed")
        # 0 = no limit
        limited(found, depth=0, running=0, total=0)
        fourth = await found.subagent(grandchild, decision={"state": "denied", "error_code": "limit_exceeded"})
        assert (fourth.state, found.ops.hub.requests[-1]["local_check"]) == ("denied", "passed")
        limited(found, depth=1)
        nested = await found.subagent(child, decision={"state": "rejected", "error_code": "limit_exceeded"})
        assert nested.answer is not None
        assert nested.answer["error"]["message"].startswith("Subagents may be nested at most 1 level deep,")

    run(rig, body)


def test_a_vm_with_an_older_guest_takes_no_child_deeper_than_2(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        limited(found, depth=5)
        parent = await found.parent()
        child, grandchild = uuid7(), uuid7()
        assert (await found.subagent(parent, child=child)).state == "succeeded"
        assert (await found.subagent(child, child=grandchild)).state == "succeeded"
        vm = await found.ops.vm()
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
                " VALUES ('old', 'golden-old', '2.1.330', '0.2.0', 'sha256:0', 'ready')"
            )
            await conn.execute("UPDATE runner.vm SET golden_version = 'old' WHERE id = %s", (vm.id,))
        op = await found.subagent(grandchild, decision={"state": "rejected", "error_code": "limit_exceeded"})
        assert op.answer is not None
        assert op.answer["error"]["message"] == (
            "Subagents may be nested at most 2 levels deep on the computer of this task until it runs the current"
            " guest version. Do this work in this session."
        )
        # a child of depth 2 still fits that guest
        assert (await found.subagent(child)).state == "succeeded"

    run(rig, body)


def test_a_full_vm_never_refuses_a_child(rig: Rig) -> None:
    """HOT-32: a child belongs to running work - it is never refused because a VM is full (measured full here); where
    it is placed is `vm.lifecycle`'s (ADR-075 addendum 9), a reserve for children is kept when new tasks are placed
    (`vm.room`)."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()

        async def session_room(row: Any) -> Room:
            return Room(False, 512, 2048, 1.1, 1.2)  # full: RAM and CPU used up

        vars(env.context)[vm_tasks.MANAGER_KEY] = SimpleNamespace(
            env=SimpleNamespace(db=found.env.pool, session_room=session_room)
        )
        for n in range(11):  # eleven children run: no number and no full VM refuses the twelfth
            await add_child(found, parent, "working", n)
        assert (await found.subagent(parent)).state == "succeeded"

    run(rig, body)


async def add_child(found: Any, parent: str, state: str, n: int) -> str:
    sid = f"01930006-0000-7000-8000-{n:012d}"
    async with found.env.pool.connection() as conn, conn.transaction():
        row = await found.ops.vm()
        await records.insert(
            conn,
            session_id=sid,
            task_id=TASK,
            org_id=row.org_id,
            wg_id=row.wg_id,
            parent_id=parent,
            depth=1,
            owner_id=(await found.stored(parent)).owner_id,
            created_at=(await found.stored(parent)).created_at,
        )
        await records.update(conn, sid, state=state, vm_id=row.id)
    return sid


def test_no_number_of_running_children_refuses_one_locally(rig: Rig) -> None:
    """ADR-075 addendum 2: an older hub's `subagent_max_running` is read past; running children refuse nothing."""

    async def body(env: Any) -> None:
        found = await setup(env)
        limited(found, running=1, total=0)
        parent = await found.parent()
        for n in range(3):
            await add_child(found, parent, "working", n)
        pending = await found.ops.request(parent, "subagent.request", {"purpose": "p", "prompt": "q"})
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'accepted' WHERE id = %s", (pending,))
        assert (await found.subagent(parent)).state == "succeeded"
        assert found.ops.hub.requests[-1]["local_check"] == "passed"

    run(rig, body)


def test_ten_children_of_a_task_refuse_an_eleventh_locally(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        limited(found)
        parent = await found.parent()
        for n in range(10):
            await add_child(found, parent, "stopped", n)
        op = await found.subagent(parent, decision={"state": "rejected", "error_code": "limit_exceeded"})
        assert (op.state, op.error_code) == ("rejected", "limit_exceeded")
        assert op.answer is not None
        assert op.answer["error"]["message"] == (
            "This task already started 10 subagents, the limit of this platform (setting subagent_max_total). A"
            " subagent that ended counts as well, so an end frees no place. subagent.instruct still reaches a subagent"
            " of this session that has not ended."
        )
        # nine ended children leave room for one more
        async with found.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session WHERE id = %s", ("01930006-0000-7000-8000-000000000009",))
        assert (await found.subagent(parent)).state == "succeeded"

    run(rig, body)
