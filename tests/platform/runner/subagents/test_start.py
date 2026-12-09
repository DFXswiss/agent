"""U-RUN-subagents: request, approval and start of child sessions (05-runner.md section 13, 03-api.md sections 8.3
and 9, ADR-017) with the contract-checking hub of the RUN-07 kit and the fake guest link of RUN-04."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_guest.schema import SchemaSet
from agent_runner.crypto.ids import uuid7
from agent_runner.model import gateways
from agent_runner.prompts.resume import child_model, desired_of
from agent_runner.sessions import records
from agent_runner.sessions.desired import Desired
from agent_runner.sessions.records import LocalSession
from agent_runner.sessions.service import SessionService
from agent_runner.startguard import reconcile
from agent_runner.subagents.controller import child_desired, inherited
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.room import Room

from ..reconcile.rig import Rig
from ..sessions.kit import OWNER, wire
from .kit import PROMPT, PURPOSE, TASK, run, setup

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")


def creates(found: Any) -> list[dict[str, Any]]:
    return [value for name, value in found.guest.calls if name == "create_session"]


def limited(found: Any, depth: int = 2, running: int = 3, total: int = 10, runtime: int = 0) -> None:
    """The hub's subagent settings in the desired state the session area keeps (ADR-088 section 2)."""
    found.env.context.session_service = found.service
    found.service.env.desired = {
        "limits": {
            "api": 1,
            "subagent_max_depth": depth,
            "subagent_max_running": running,
            "subagent_max_total": total,
            "subagent_max_runtime_seconds": runtime,
        }
    }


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
        # a current guest (ADR-088): the child answers each instruction and keeps running (`test_turns.py`: older)
        assert context.endswith(
            f"- You are a subagent session of session `{parent}` for task `{TASK}`; answer each instruction of your"
            " main agent with your last message of that turn; you keep running and receive further instructions"
            " until your main agent stops you; you may request further subagents only via `subagent.request`."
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


def test_a_model_no_allowed_access_serves_fails_the_request_with_its_reason(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()  # on `platform`: the owner's preference is the parent's access here
        op = await found.subagent(parent, model_id="claude-opus-5-5")
        assert (op.state, op.error_code) == ("failed", "model_not_allowed")
        assert op.answer is not None
        assert op.answer["error"]["message"] == (
            "The model claude-opus-5-5 is not served by any model access of the owner's preference platform."
        )
        assert creates(found) == []
        assert "runner.subagents model_refused" in "\n".join(found.lines)

    run(rig, body)


def test_a_child_without_a_model_takes_its_parents_binding(rig: Rig) -> None:
    """ADR-791 section 2: a child that names no model and runs no task's model takes its parent's binding - family and
    model (here the parent's bound model, not the model its row names) -, so a task never mixes provider families
    without a model someone chose. A requested model, an unknown or an unbound parent leave the child as it is."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        pro = "deepseek/deepseek-v4-pro"
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET bound_family = 'openrouter', bound_model_id = %s WHERE id = %s",
                (pro, parent),
            )
        assert (await found.stored(parent)).model_id != pro
        child = uuid7()
        assert (await found.subagent(parent, child=child)).state == "succeeded"
        async with found.env.pool.connection() as conn:
            cur = await conn.execute("SELECT bound_family, bound_model_id FROM runner.session WHERE id = %s", (child,))
            assert await cur.fetchone() == ("openrouter", pro)
        senv = found.ops.kit.session_env
        row = await found.stored(parent)
        plain = child_desired(senv.desired, row, str(uuid7()))
        assert (await inherited(senv, row, plain)).bound_family == "openrouter"
        asked = child_desired(senv.desired, row, str(uuid7()), model_id="deepseek/deepseek-v4.1-flash-1017")
        assert await inherited(senv, row, asked) == asked
        assert await inherited(senv, replace(row, id=str(uuid7())), plain) == plain
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = NULL WHERE id = %s", (parent,))
        senv.desired = {"sessions": []}
        assert await inherited(senv, row, plain) == plain
        # a parent that ran since before the binding: bound at the hub only (`binding` of its entry)
        hub_bound = replace(desired_of(senv, row), bound_family="openrouter", bound_model_id=pro)
        senv.desired = {"sessions": [wire(hub_bound)]}
        taken = await inherited(senv, row, plain)
        assert (taken.bound_family, taken.bound_model_id) == ("openrouter", pro)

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
        # the week of its model's family counts for a running session on a required model (ADR-641 section 6); a
        # bound session runs its bound model as a required one (ADR-791), whatever its entry names now
        flash_row, plain_row, main_row = [await found.stored(sid) for sid in (flash, plain, parent)]
        async with found.env.pool.connection() as conn:  # the kit's main session was stored, not resolved: bind it
            await conn.execute(
                "UPDATE runner.session SET bound_family = 'openrouter', bound_model_id = model_id WHERE id = %s",
                (parent,),
            )
        assert await gateways.required_week(senv, flash_row) == flash_row.model_id
        assert await gateways.required_week(senv, replace(flash_row, model_id=None)) is None
        assert await gateways.required_week(senv, plain_row) == plain_row.model_id
        assert await gateways.required_week(senv, main_row) == main_row.model_id
        other = "claude-fable-5-2" if main_row.model_id != "claude-fable-5-2" else "claude-opus-5-5"
        senv.desired = {"sessions": [wire(replace(main, model_id_pref=other, model_required=True))]}
        assert await gateways.required_week(senv, main_row) == main_row.model_id  # the task's model changed
        # sessions from before the binding: only the model their entry requires, or a child's requested one
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET bound_family = NULL, bound_model_id = NULL")
        assert await gateways.required_week(senv, flash_row) == flash_row.model_id
        assert await gateways.required_week(senv, plain_row) is None
        assert await gateways.required_week(senv, main_row) is None
        listed = wire(replace(main, model_id_pref=main_row.model_id, model_required=True))
        senv.desired = {"sessions": [listed]}
        assert await gateways.required_week(senv, main_row) == main_row.model_id

    run(rig, body)


def test_a_stalled_child_is_set_up_again_on_its_requested_model(rig: Rig) -> None:
    """Review 2 of #641: a child that asked for a model of its own keeps it when its stalled start is set up again
    (`startguard.reconcile`), also when the hub's entry names the task's model as a required one (ADR-641 section 2);
    a child that asked for none is set up again on what that entry names."""

    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        flash, plain = uuid7(), uuid7()
        assert (await found.subagent(parent, child=flash, model_id="deepseek/deepseek-v4.1-flash-1017")).state == (
            "succeeded"
        )
        assert (await found.subagent(parent, child=plain)).state == "succeeded"
        senv = found.ops.kit.session_env
        task_model = "claude-fable-5-2"
        entries = []
        for child in (flash, plain):
            stored = await found.stored(child)
            assert stored.state == "agent_starting"
            entries.append(wire(replace(desired_of(senv, stored), model_id_pref=task_model, model_required=True)))
        senv.desired = {"sessions": entries}  # the hub lists both children with the task's model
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
        assert (kept.session_id, kept.model_id_pref, kept.model_required) == (
            flash,
            "deepseek/deepseek-v4.1-flash-1017",
            True,
        )
        assert (task.session_id, task.model_id_pref, task.model_required) == (plain, task_model, True)

    run(rig, body)


def test_a_model_outside_the_catalog_is_rejected_before_registration(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        parent = await found.parent()
        op = await found.subagent(
            parent, model_id="vendor/not-in-catalog", decision={"state": "rejected", "error_code": "model_not_allowed"}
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
        # with the settings the sentence names the current limits; another denial keeps the hub's code only
        limited(found, depth=5, running=50, total=0)
        again = await found.subagent(parent, decision={"state": "denied", "error_code": "limit_exceeded"})
        assert again.answer is not None
        assert again.answer["error"]["message"] == (
            f"A subagent limit of this platform is reached ({settings}; current limits: depth 5, no limit per task,"
            " no runtime limit). Stop a subagent with subagent.stop or wait until one ends."
        )
        budget = await found.subagent(parent, decision={"state": "denied", "error_code": "budget_exceeded"})
        assert budget.answer is not None
        assert budget.answer["error"] == {"code": "budget_exceeded"}

    run(rig, body)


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
            "This task already started 10 subagents, the limit of this platform (setting subagent_max_total). Give"
            " further instructions to a subagent it has with subagent.instruct."
        )
        # nine ended children leave room for one more
        async with found.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.session WHERE id = %s", ("01930006-0000-7000-8000-000000000009",))
        assert (await found.subagent(parent)).state == "succeeded"

    run(rig, body)
