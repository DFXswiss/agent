"""U-HUB-device-api (sessions sections): `sessions`, `pending_prompts` and `delivered_prompt_event_ids` of
`GET /v1/device/state` (03-api.md sections 4.6.3, 6.1)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub import features
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.device.access import device_view
from agent_hub.device.state import StateRequest
from agent_hub.handling.settings import DEFAULTS
from agent_hub.sessions import prompts, question_rule, review2, run_files, run_lifetime, test_rule, work_cap
from agent_hub.sessions.device_state import provide
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk


def org_desk(world: World) -> Desk:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    return desk


def state(fleet: Fleet, device: Actor) -> dict[str, Any]:
    response = fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def prompt_ids(desk: Desk, task: str) -> list[str]:
    return [
        str(row[0])
        for row in desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task)
    ]


def test_a_new_session_with_its_first_prompt(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, session = desk.started()
    answer = state(fleet, desk.scene.device)
    assert answer["sessions"] == [
        {
            "session_id": session,
            "task_id": task,
            "org_id": desk.org,
            "wg_id": desk.wg,
            "state": "requested",
            "parent_session_id": None,
            "depth": 0,
            "owner_id": desk.scene.writer.id,
            "model_access_pref": "auto",
            # the role model the hub stored on the new task, DFX's model of a session (ADR-1012 section 4)
            "model_id_pref": DEFAULTS["session_model"],
            "github_identity": None,
            "task_github_identity": None,
            "fallback": {"own_to_dfx": False, "operator_to_platform": True},
            "model_consent": False,
            # the size of the workgroup's session VM in packages (13-work-vm.md section 2)
            "vm_cpus": 4,
            # the VM the hub names (rule E-110): a new one, which the device makes under this ID
            "vm": {
                "id": desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", session)[0][0],
                "create": {"cpus": 4, "memory_mib": 8192, "disk_gib": 60, "image": "session"},
            },
            # the class of the device: the RAM and disk per core of a new VM (owner decision of 2026-12-14)
            "vm_class": "M6",
            # the program the task is pinned to (ADR-1027 owner decision 6): the runner names it to the guest
            "agent_program": "claude-code",
            # the hub's order to rest at the unit's lifetime between turns instead of failing (task 01a29fc0)
            "rest_at_limit": True,
            # the access order the hub made when it placed the session (ADR-818 section 5): the owner has no access -
            # of the access kind the task is pinned to (its workgroup's default, ADR-1027), and no other is tried
            "access": {
                "seq": 1,
                "kind": None,
                "wait": None,
                "cause": {"trigger": "start", "reason": "combination_unavailable", "detail": "credential"},
            },
        }
    ]
    first = prompt_ids(desk, task)
    scope_seq = desk.rows("SELECT scope_seq FROM hub.event WHERE id = %s", first[0])[0][0]
    assert answer["pending_prompts"] == [
        {"task_id": task, "session_id": session, "scope_id": desk.wg, "scope_seq": scope_seq, "event_id": first[0]}
    ]
    assert answer["delivered_prompt_event_ids"] == {session: []}
    assert state(fleet, desk.scene.other_device)["sessions"] == []


def test_delivery_follows_the_working_transitions(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'platform', 'deepseek/deepseek-v4.1-flash-1017', 'de', %s)",
        desk.scene.writer.id,
        desk.hub.clock(),
    )
    # the organization's model of a session, which the hub stores on the new task as its role model (ADR-1012)
    desk.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, 'claude-fable-5-2', 'claude-opus-5-5',"
        " 'deepseek/deepseek-v4.1-flash-1017', 'session', %s, %s)",
        desk.org,
        desk.scene.writer.id,
        desk.hub.clock(),
    )
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    desk.prompt(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task)
    ids = prompt_ids(desk, task)
    answer = state(fleet, desk.scene.device)
    assert answer["sessions"][0]["model_access_pref"] == "platform"
    assert answer["sessions"][0]["model_id_pref"] == "deepseek/deepseek-v4.1-flash-1017"
    # the owner's fallback settings and the task's consent (KOR-50, ADR-081 sections 1 and 5)
    desk.execute(
        "UPDATE hub.user_settings SET fallback_own_to_dfx = true, fallback_operator_to_platform = false"
        " WHERE user_id = %s",
        desk.scene.writer.id,
    )
    desk.execute("UPDATE hub.task SET model_consent = true WHERE id = %s", task)
    found = state(fleet, desk.scene.device)["sessions"][0]
    assert (found["fallback"], found["model_consent"]) == ({"own_to_dfx": True, "operator_to_platform": False}, True)
    assert [item["event_id"] for item in answer["pending_prompts"]] == ids[1:]
    assert answer["delivered_prompt_event_ids"] == {session: ids[:1]}
    desk.walk(session, "idle", "working")
    answer = state(fleet, desk.scene.device)
    assert [item["event_id"] for item in answer["pending_prompts"]] == ids[2:]
    assert answer["delivered_prompt_event_ids"] == {session: ids[:2]}
    desk.transition(session, "stopping")
    answer = state(fleet, desk.scene.device)
    assert answer["sessions"][0]["state"] == "stopping"
    assert answer["pending_prompts"] == []
    assert answer["delivered_prompt_event_ids"] == {session: ids[:2]}
    desk.transition(session, "stopped")
    answer = state(fleet, desk.scene.device)
    # the undelivered prompt goes to the next main session the hub started for it (KOR-11, NA-04)
    (following,) = answer["sessions"]
    assert following["session_id"] != session
    assert following["resume_from"] == session
    assert [(item["session_id"], item["event_id"]) for item in answer["pending_prompts"]] == [
        (following["session_id"], ids[2])
    ]
    assert answer["delivered_prompt_event_ids"] == {following["session_id"]: []}


def test_a_restart_on_the_same_device_resumes(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, first = desk.started()
    desk.walk(first, "prompt_delivering", "working")
    desk.prompt(desk.scene.writer, task)  # never delivered: the session fails first
    # a failure of the session's own work (a failure of the platform gets its automatic attempt, HOT-51)
    desk.transition(first, "failed", "oom")
    desk.hub.clock.advance(3)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    ids = prompt_ids(desk, task)
    answer = state(fleet, desk.scene.device)
    assert [item["session_id"] for item in answer["sessions"]] == [second]
    assert answer["sessions"][0]["resume_from"] == first
    assert [item["event_id"] for item in answer["pending_prompts"]] == ids[2:]
    assert answer["delivered_prompt_event_ids"] == {second: []}


def test_a_restart_on_another_device_resumes_too(world: World, fleet: Fleet) -> None:
    """The conversation continues on any device (ADR-072): the next main session names the previous one wherever it
    ran; the runner restores the task's checkpoint there."""
    desk = org_desk(world)
    task, first = desk.started()
    desk.transition(first, "stopped")
    desk.offline(desk.scene.device)
    desk.online(desk.scene.other_device)
    desk.hub.clock.advance(1)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    answer = state(fleet, desk.scene.other_device)
    assert [item["session_id"] for item in answer["sessions"]] == [second]
    assert answer["sessions"][0]["resume_from"] == first
    # a third main session back on the first device resumes from the second, which ran on the other device
    desk.transition(second, "stopped", device=desk.scene.other_device)
    desk.offline(desk.scene.other_device)
    desk.online(desk.scene.device)
    desk.hub.clock.advance(1)
    third = desk.prompt(desk.scene.writer, task).json()["session_id"]
    found = state(fleet, desk.scene.device)["sessions"]
    assert [item["session_id"] for item in found] == [third]
    assert found[0]["resume_from"] == second


def test_children_and_unassigned_workgroups(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, main = desk.started()
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'requested', %s)",
        child,
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        desk.scene.device.id,
        main,
        desk.hub.clock() + timedelta(seconds=1),
    )
    answer = state(fleet, desk.scene.device)
    assert [(item["session_id"], item["depth"], item["parent_session_id"]) for item in answer["sessions"]] == [
        (main, 0, None),
        (child, 1, main),
    ]
    assert "resume_from" not in answer["sessions"][1]
    assert set(answer["delivered_prompt_event_ids"]) == {main}
    # a device unassigned in the verified log reads no session of that workgroup any more
    with desk.hub.pool.connection() as connection:
        view = device_view(connection, desk.scene.device.id, desk.hub.config.platform_root_key)
        unassigned = replace(view, orgs=tuple(replace(item, wgs=(), reads_org=False) for item in view.orgs))
        request = StateRequest(
            connection=connection,
            device_id=UUID(desk.scene.device.id),
            view=unassigned,
            now=desk.hub.clock(),
            config=desk.hub.config,
        )
        assert provide(request) == {
            "vm_class": "M6",
            "default_cpus": 1,
            "session_vm_order": {},  # ADR-1872: no session of the device, no order of its VMs
            "test_rule": test_rule.rule(desk.hub.config.features),
            "question_rule": question_rule.rule(desk.hub.config.features),
            "warm_pool": desk.hub.config.features.enabled(features.WARM_VM_POOL),
            "work_max_cpus": work_cap.work_max_cpus(desk.hub.config.features),
            "work_cap_scopes": work_cap.work_cap_scopes(desk.hub.config.features),
            "report_vm_purpose": True,
            "work_start_scope": True,
            "report_vm_assignment": True,
            "report_job_disk": True,
            "transition_resets": True,
            "starts_ahead": True,
            "start_steps_ahead": True,
            "run_vm_lifetime": run_lifetime.policy(desk.hub.config.features),
            "test_run_files": run_files.policy(desk.hub.config.features),
            # ADR-1882: the hub's Review 2 model of each base with a preferred one, whatever the acceptance says
            "review2_models": review2.models(),
            # ADR-1882 amendment of 2026-12-23: no session, no task whose Review 2 fell back
            "review2_fallbacks": {},
            # ADR-1882 second amendment of 2026-12-23: no session, no task that cannot start the preferred model
            "review2_task_models": {},
            "sessions": [],
            "pending_prompts": [],
            "delivered_prompt_event_ids": {},
            "prompt_queue": {"via_agent": [], "withdrawn": []},
            "restore_reports": True,
        }
        # ADR-1824: the device state carries the switch `warm_vm_pool` of the hub's environment, off and on
        for switches, warm in (
            (features.Switches("prd"), False),
            (features.Switches("stg", frozenset({features.WARM_VM_POOL})), True),
        ):
            switched = replace(request, config=replace(desk.hub.config, features=switches))
            assert provide(switched)["warm_pool"] is warm
        # ADR-2194: the question rule follows the hub's switch `work_through`, null while it is off
        for switches, reasons in (
            (features.Switches("prd"), None),
            (features.Switches("dev", frozenset({features.WORK_THROUGH})), {"reasons": list(question_rule.REASONS)}),
        ):
            switched = replace(request, config=replace(desk.hub.config, features=switches))
            assert provide(switched)["question_rule"] == reasons


def test_only_the_last_hundred_delivered_prompts(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, session = desk.started()
    desk.scene.append(desk.scene.writer, *[desk.prompt_event(desk.scene.writer, task) for _ in range(101)])
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        for seq in range(2, 2 + 2 * 102):
            connection.execute(
                "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, %s, %s, %s,"
                " %s)",
                (session, seq, "working" if seq % 2 == 0 else "idle", now, now),
            )
        connection.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", (session,))
    ids = prompt_ids(desk, task)
    assert len(ids) == 102
    answer = state(fleet, desk.scene.device)
    assert answer["delivered_prompt_event_ids"] == {session: ids[2:]}
    assert answer["pending_prompts"] == []


def test_session_of_a_prompt_before_any_session(desk: Desk) -> None:
    task, session = desk.started()
    with desk.hub.pool.connection() as connection:
        assert prompts.session_of(connection, task, desk.hub.clock()) == session
        assert prompts.session_of(connection, task, desk.hub.clock() - timedelta(seconds=1)) is None


def test_a_prompt_while_stopping_never_resumes_the_stopping_session(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, first = desk.started()
    desk.walk(first, "prompt_delivering", "working", "stopping")
    desk.hub.clock.advance(1)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert second != first
    desk.hub.clock.advance(1)
    desk.transition(first, "stopped")
    found = state(fleet, desk.scene.device)["sessions"]
    assert [item["session_id"] for item in found] == [second]
    assert "resume_from" not in found[0]


def test_a_refused_prompt_is_consumed(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, session = desk.started()
    desk.walk(session, "prompt_delivering", "working", "idle")
    desk.prompt(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task)
    ids = prompt_ids(desk, task)
    with desk.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=desk.hub.clock(),
                actor_kind="device",
                actor_id=UUID(desk.scene.device.id),
                action="session.prompt_refused",
                result="ok",
                session_id=UUID(session),
                detail={"reason": "unregistered"},
            ),
        )
    desk.transition(session, "working")
    answer = state(fleet, desk.scene.device)
    assert answer["pending_prompts"] == []
    assert answer["delivered_prompt_event_ids"] == {session: ids}


def test_a_session_of_a_closed_task_says_so(world: World, fleet: Fleet) -> None:
    """ADR-080 section 5: the runner deletes the work VMs of a closed task at once; absent means open."""
    desk = org_desk(world)
    task, session = desk.started()
    _other, open_session = desk.started()
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", desk.hub.clock(), task)
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert found[session]["task_closed"] is True
    assert "task_closed" not in found[open_session]


def log_query(desk: Desk, task: str, session: str, outcome: str | None) -> None:
    """One attempt of a production log query of the task in the hub's record (ADR-775), `outcome` None while it runs."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', %s, %s, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, outcome, None if outcome is None else 3, now, None if outcome is None else now,
    )  # fmt: skip


def test_a_task_that_read_production_logs_says_so_after_its_close_and_on_another_device(
    world: World, fleet: Fleet
) -> None:
    """ADR-775 section 3: every session entry of a task the hub ran a log query for that answered or has not finished
    carries `logs_read`; the record is never deleted, so the mark survives the close (the runner wipes the task's
    local traces) and a continuation on another device. A query that ended otherwise, or one of another task, marks
    nothing; absent means false."""
    desk = org_desk(world)
    task, first = desk.started()
    _other, other_session = desk.started()
    log_query(desk, task, first, "upstream_error")
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert "logs_read" not in found[first]
    log_query(desk, task, first, None)  # still running: its lines may already reach the session
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert found[first]["logs_read"] is True
    assert "logs_read" not in found[other_session]
    log_query(desk, task, first, "ok")
    # the task is closed (the runner wipes its traces), then prompted again on another device
    desk.transition(first, "stopped")
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", desk.hub.clock(), task)
    desk.offline(desk.scene.device)
    desk.online(desk.scene.other_device)
    desk.hub.clock.advance(1)
    second = desk.prompt(desk.scene.writer, task).json()["session_id"]
    (moved,) = state(fleet, desk.scene.other_device)["sessions"]
    assert (moved["session_id"], moved["resume_from"], moved["logs_read"]) == (second, first, True)


def test_the_main_session_of_a_hosted_orchestrator_says_a_suspend_keeps_it(world: World, fleet: Fleet) -> None:
    """ADR-320 section 4 (2026-12-10): the main session of a hosted orchestrator's task carries `orchestrator_kept`
    (`hosted.keeps_on_suspend`), so the runner's golden switch may pause it and move its VM to a new golden; the main
    session of any other task carries nothing (absent means false)."""
    desk = org_desk(world)
    task, main = desk.started()
    _other, other_main = desk.started()
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert "orchestrator_kept" not in found[main]
    desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        desk.scene.writer.id,
        desk.hub.clock(),
    )
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert found[main]["orchestrator_kept"] is True
    assert "orchestrator_kept" not in found[other_main]
    # no orchestrator is paired yet, so no prompt waits for its claim (`hosted.prompt_gate`; `agents/test_vm_claim.py`)
    assert "orchestrator_gate" not in found[main]
    assert "orchestrator_gate" not in found[other_main]
    # the hub's order to rest at the unit's lifetime (task 01a29fc0): every main session with a lifetime, not the
    # orchestrator's, which has none
    assert "rest_at_limit" not in found[main]
    assert found[other_main]["rest_at_limit"] is True


def test_the_vm_the_hub_named_is_the_preference_until_the_sessions_vm_is_known(world: World, fleet: Fleet) -> None:
    """ADR-3028: a session the hub placed into a running session VM is listed with that VM as `vm_id_pref`, so its
    runner takes it first - for a main session and for a subagent. An operator's choice goes before it, a VM that does
    not run any more is not named, and once the session's own VM is known nothing is."""
    desk = org_desk(world)
    vm = desk.vm(desk.scene.device, "running")
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " join_vm_id, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'requested', %s, %s)",
        child, task, desk.org, desk.wg, desk.scene.writer.id, desk.scene.device.id, session, vm, desk.hub.clock(),
    )  # fmt: skip

    def named() -> tuple[str | None, str | None]:
        listed = {entry["session_id"]: entry for entry in state(fleet, desk.scene.device)["sessions"]}
        return listed[session].get("vm_id_pref"), listed[child].get("vm_id_pref")

    assert desk.rows("SELECT join_vm_id FROM hub.session WHERE id = %s", session) == [(vm,)]
    assert named() == (vm, vm)
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, child)
    assert named() == (vm, None)
    grant_operator(desk, fleet, desk.scene.writer)
    chosen = desk.vm(desk.scene.device, "running")
    body = {"device_id": desk.scene.device.id, "vm_id": chosen}
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json=body).status_code == 200
    assert named() == (chosen, None)
    desk.execute("UPDATE hub.task SET placement_device_id = NULL, placement_vm_id = NULL WHERE id = %s", task)
    desk.execute("UPDATE hub.vm SET state = 'stopped' WHERE id = %s", vm)
    assert named() == (None, None)


def test_every_entry_names_the_vm_the_device_runs_the_session_in(world: World, fleet: Fleet) -> None:
    """Rule E-110: a start, a resume and a subagent name one VM each - a new one with its size and image, the same one
    without them once the device made it, an operator's choice until the session has a VM - and null only without a
    decision of the hub."""
    desk = org_desk(world)
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'requested', %s)",
        child, task, desk.org, desk.wg, desk.scene.writer.id, desk.scene.device.id, session, desk.hub.clock(),
    )  # fmt: skip

    def named() -> tuple[Any, Any]:
        listed = {entry["session_id"]: entry for entry in state(fleet, desk.scene.device)["sessions"]}
        return listed[session]["vm"], listed[child]["vm"]

    [(new,)] = desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", session)
    size = {"cpus": 4, "memory_mib": 8192, "disk_gib": 60, "image": "session"}
    assert named() == ({"id": new, "create": size}, None)
    grant_operator(desk, fleet, desk.scene.writer)
    chosen = desk.vm(desk.scene.device, "running")
    body = {"device_id": desk.scene.device.id, "vm_id": chosen}
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json=body).status_code == 200
    assert named() == ({"id": chosen, "create": None}, None)
    vm = desk.vm(desk.scene.device, "stopped")
    desk.execute(
        "UPDATE hub.session SET vm_id = %s, named_vm_id = %s, state = 'suspended' WHERE id = ANY(%s::uuid[])",
        vm, vm, [session, child],
    )  # fmt: skip
    assert named() == ({"id": vm, "create": None}, {"id": vm, "create": None})
    # a VM of another device or workgroup, and a deleted one, is no order
    for change in ("device_id = gen_random_uuid()", "wg_id = gen_random_uuid()", "state = 'deleted'"):
        [(device, wg, before)] = desk.rows("SELECT device_id, wg_id, state FROM hub.vm WHERE id = %s", vm)
        desk.execute(f"UPDATE hub.vm SET {change} WHERE id = %s", vm)
        assert named() == (None, None), change
        desk.execute("UPDATE hub.vm SET device_id = %s, wg_id = %s, state = %s WHERE id = %s", device, wg, before, vm)
    # one that is replaced and still there is served until the hub named the next one
    desk.execute("UPDATE hub.vm SET replaced_by = %s WHERE id = %s", chosen, vm)
    assert named() == ({"id": vm, "create": None}, {"id": vm, "create": None})


def test_a_session_of_a_test_workgroup_asks_for_a_vm_of_its_own(world: World, fleet: Fleet) -> None:
    """ADR-112: every session of a test workgroup is `vm_dedicated` - no chosen VM is named for it; absent: false."""
    desk = org_desk(world)
    task, session = desk.started()
    vm = desk.vm(desk.scene.device, "running")
    # the same VM stored without an operator's choice is no choice (rule E-78, `load.task_pin`)
    desk.execute("UPDATE hub.task SET placement_device_id = %s, placement_vm_id = %s WHERE id = %s",
                 desk.scene.device.id, vm, task)  # fmt: skip
    item = {entry["session_id"]: entry for entry in state(fleet, desk.scene.device)["sessions"]}[session]
    assert (item.get("vm_dedicated"), item.get("vm_id_pref")) == (None, None)
    grant_operator(desk, fleet, desk.scene.writer)
    chosen = {"device_id": desk.scene.device.id, "vm_id": vm}
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json=chosen).status_code == 200
    item = {entry["session_id"]: entry for entry in state(fleet, desk.scene.device)["sessions"]}[session]
    assert (item.get("vm_dedicated"), item.get("vm_id_pref")) == (None, vm)
    desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, %s)",
        desk.wg, desk.scene.writer.id, desk.hub.clock(),
    )  # fmt: skip
    item = {entry["session_id"]: entry for entry in state(fleet, desk.scene.device)["sessions"]}[session]
    assert item["vm_dedicated"] is True
    assert "vm_id_pref" not in item
    [(own,)] = desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", session)
    assert item["vm"]["id"] == own != vm  # the order names the task's own VM too
