"""U-HUB-coordinator: whether the hub leads the pull requests of a workgroup, a setting of the workgroup (owner order of
2026-12-28, which replaces the feature switch of ADR-1417's addendum "The hub leads every pull request";
`agent_hub.coordinator.hubleads`, `agent_hub.coordinator.routes`) - the record and its routes, the enrolment per
workgroup (`agent_hub.coordinator.enrol`) and the readers of the coordinator (`store.STEP_ROW`, `store.leading`),
against a real PostgreSQL. Off by default; nothing here sets a feature switch."""

from __future__ import annotations

import secrets
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.coordinator import enrol, hubleads, store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.modes import catalog
from agent_hub.modes import choice as mode_choice
from agent_hub.modes import store as mode_store
from agent_hub.modes.catalog import Mode
from agent_hub.orgs import rights
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.sessions.effects import Effects
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import HEAD, NUMBER, _now, _on, _pull, _session, _state, _sweep
from tests.platform.hub.kept import history
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

DEFAULT = {"enabled": False, "set_by": None, "set_at": None}


def _path(ops: Ops, wg: str | None = None) -> str:
    return f"/v1/workgroups/{wg or ops.desk.wg}/hub-leads"


def _put(ops: Ops, enabled: bool, *, actor: Any = None, **options: Any) -> tuple[int, Any]:
    client = actor.browser if hasattr(actor, "browser") else actor
    return error((client or ops.scene.admin.browser).put(_path(ops), json={"enabled": enabled}, **options))


def _rows(ops: Ops) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT wg_id::text, org_id::text, enabled, set_by::text FROM hub.wg_hub_leads"
    )
    return rows


def _modes(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT mode, state, way FROM hub.task_mode WHERE task_id = %s ORDER BY mode", task
    )
    return rows


def _enrol(ops: Ops) -> int:
    hub = ops.hub.app.state.hub
    return enrol.enrol(SimpleNamespace(pool=ops.hub.pool, clock=hub.clock, config=hub.config))


def _wanted(ops: Ops) -> list[UUID]:
    with transaction(ops.hub.pool) as connection:
        return enrol.wanted(connection)


def _session_agent(ops: Ops, session: str) -> Any:
    """A client of an agent of the admin whose pairing belongs to `session`: it acts as a session."""
    agent = stored_agent(ops.hub, UUID(ops.scene.admin.id))
    ops.desk.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        session,
        ops.device.id,
        secrets.token_bytes(64),
        agent.agent_id,
    )
    return agent.client(ops.hub)


# ------------------------------------------------------------------------------------------------- the record


def test_an_admin_sets_it_every_member_reads_it_and_a_change_is_audited_and_kept(ops: Ops) -> None:
    scene, desk = ops.scene, ops.desk
    assert error(scene.reader.browser.get(_path(ops))) == (200, DEFAULT)  # off without a row
    status, on = _put(ops, True)
    assert (status, on["enabled"], on["set_by"]) == (200, True, scene.admin.id)
    assert on["set_at"] is not None
    for member in (scene.reader, scene.writer, scene.admin):
        assert error(member.browser.get(_path(ops))) == (200, on)
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.admin.id)]
    # the same value again writes nothing and keeps the time it was set
    assert _put(ops, True) == (200, on)
    assert len(audit_rows(desk, hubleads.AUDIT)) == 1
    # switched off, the row stays (E-66) and its history keeps the value before
    status, off = _put(ops, False)
    assert (status, off["enabled"], off["set_by"]) == (200, False, scene.admin.id)
    assert _rows(ops) == [(desk.wg, desk.org, False, scene.admin.id)]
    assert _put(ops, False) == (200, off)
    rows = audit_rows(desk, hubleads.AUDIT)
    assert [(row[0], str(row[1]), str(row[2]), row[3]) for row in rows] == [
        ("user", scene.admin.id, desk.wg, {"enabled": True}),
        ("user", scene.admin.id, desk.wg, {"enabled": False}),
    ]
    kept = history(desk.hub.pool, "wg_hub_leads")
    assert [(op, old["enabled"], kind) for op, _key, old, kind, _sel in kept] == [("update", True, "wg")]
    targets = desk.rows("SELECT target_kind, target_id FROM hub.audit WHERE action = %s", hubleads.AUDIT)
    assert targets == [("workgroup", desk.wg), ("workgroup", desk.wg)]
    reads = desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.workgroup.hub_leads'")
    assert reads[0][0] >= 1  # every read is audited (`read_resource`)


def test_off_without_a_row_is_the_same_value_and_writes_nothing(ops: Ops) -> None:
    assert _put(ops, False) == (200, DEFAULT)
    assert _rows(ops) == []
    assert audit_rows(ops.desk, hubleads.AUDIT) == []


def test_only_an_admin_of_the_organization_sets_it(ops: Ops) -> None:
    scene = ops.scene
    for member in (scene.writer, scene.reader):
        assert _put(ops, True, actor=member)[0] == 403
    assert _put(ops, True, actor=scene.stranger)[0] in (403, 404)
    assert error(scene.stranger.browser.get(_path(ops)))[0] in (403, 404)
    unknown = scene.admin.browser.put(_path(ops, new_id()), json={"enabled": True})
    assert unknown.status_code == 404
    assert _rows(ops) == []


def test_a_body_that_is_no_boolean_or_names_more_is_refused(ops: Ops) -> None:
    client = ops.scene.admin.browser
    for body in ({"enabled": "true"}, {"enabled": 1}, {}, {"enabled": True, "wg": ops.desk.wg}):
        refused = client.put(_path(ops), json=body, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), body
    assert _rows(ops) == []


def test_an_archived_workgroup_is_not_set_but_still_read(ops: Ops) -> None:
    assert _put(ops, True)[0] == 200
    ops.desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", ops.desk.wg)
    assert _put(ops, False)[0] == 403
    assert error(ops.scene.reader.browser.get(_path(ops)))[1]["enabled"] is True
    assert len(audit_rows(ops.desk, hubleads.AUDIT)) == 1


def _change(ops: Ops, user: str, *, enabled: bool = True) -> dict[str, Any]:
    """`hubleads.put` of `user` in a transaction of its own, as the route runs it."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        now = ops.hub.app.state.hub.clock()
        return hubleads.put(connection, UUID(user), UUID(ops.desk.wg), enabled=enabled, now=now)


QUICK = 10
"""The seconds a change that waits for nothing may take before the test gives up on it: far above its few
milliseconds, and the test fails, not hangs, when it does wait."""


def _demote_or_archive(ops: Ops, appender: Any, change: str) -> None:
    """The projection of an append to the organization's log that demotes the admin or archives the workgroup
    (`orgs.projection.project_entry`), written under the organization's row as `orgs.append.append_batch` writes it."""
    appender.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (UUID(ops.desk.org),))
    if change == "demoted":
        appender.execute(
            "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s",
            (UUID(ops.desk.org), UUID(ops.scene.admin.id)),
        )
    else:
        appender.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", (UUID(ops.desk.wg),))


@pytest.mark.parametrize("change", ["demoted", "archived"])
def test_a_demotion_or_an_archiving_that_commits_before_the_change_gets_the_audit_lock_refuses_it(
    ops: Ops, change: str
) -> None:
    """An append that demotes the admin or archives the workgroup appends its audit rows in its own transaction
    (`orgs.append.persist_range`), so it holds the audit lock at its commit. The change's first reads do not see it
    yet; the change waits for the audit lock, reads the right and the archived state again under it and is refused."""
    desk = ops.desk
    executor = ThreadPoolExecutor(1)
    try:
        with transaction(ops.hub.pool) as appender:
            _demote_or_archive(ops, appender, change)
            appender.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # its audit rows' lock
            putting = executor.submit(_change, ops, ops.scene.admin.id)
            until_waiting(ops.hub.pool, what="the change")  # for the audit lock; not a fixed sleep (`lock_waits`)
            assert not putting.done()
        with pytest.raises(HubError) as refused:
            putting.result(timeout=30)
    finally:
        executor.shutdown(wait=True)
    assert refused.value.code == "forbidden"
    assert _rows(ops) == []
    assert audit_rows(desk, hubleads.AUDIT) == []


def test_an_append_that_holds_the_organization_s_row_does_not_make_the_change_wait(ops: Ops) -> None:
    """The blocker of the review of #3745: an append to the organization's log holds the organization's row from its
    first check to its commit, and takes the audit lock only for its audit rows. While it holds the row - its
    demotion written, the audit lock not yet taken - the change does not wait for it: it takes the audit lock, writes
    and commits first, and the append's audit rows stand after the change's in the chain."""
    desk, scene = ops.desk, ops.scene
    executor = ThreadPoolExecutor(1)
    try:
        with ops.hub.pool.connection() as appender, appender.transaction(force_rollback=True):
            _demote_or_archive(ops, appender, "demoted")
            changed = executor.submit(_change, ops, scene.admin.id).result(timeout=QUICK)
    finally:
        executor.shutdown(wait=True)
    assert (changed["enabled"], changed["set_by"]) == (True, scene.admin.id)
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.admin.id)]
    assert len(audit_rows(desk, hubleads.AUDIT)) == 1


def test_a_refusal_and_the_same_value_again_wait_for_nothing_while_the_audit_lock_is_held(ops: Ops) -> None:
    """`hubleads.put` takes the audit lock only for a new value: a refused change and the same value again answer from
    their plain reads while another transaction holds the audit lock."""
    scene = ops.scene
    assert _put(ops, True)[0] == 200
    executor = ThreadPoolExecutor(1)
    try:
        with transaction(ops.hub.pool) as holder:
            holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            same = executor.submit(_change, ops, scene.admin.id).result(timeout=QUICK)
            with pytest.raises(HubError) as refused:
                executor.submit(_change, ops, scene.writer.id).result(timeout=QUICK)
    finally:
        executor.shutdown(wait=True)
    assert (same["enabled"], same["set_by"]) == (True, scene.admin.id)
    assert refused.value.code == "forbidden"
    assert len(audit_rows(ops.desk, hubleads.AUDIT)) == 1


def test_two_admins_who_switch_it_on_at_once_write_it_once(ops: Ops) -> None:
    """Two first changes to on for a workgroup without a row: the second waits for the audit lock the first holds, reads
    the first one's row under it, writes nothing and answers it - one audit row, no history, the winner's `set_by`."""
    desk, scene = ops.desk, ops.scene
    desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", desk.org, scene.writer.id
    )
    executor = ThreadPoolExecutor(1)
    try:
        with ops.hub.pool.connection() as first, first.transaction():
            now = ops.hub.app.state.hub.clock()
            won = hubleads.put(first, UUID(scene.admin.id), UUID(desk.wg), enabled=True, now=now)
            second = executor.submit(_change, ops, scene.writer.id)
            until_waiting(ops.hub.pool, what="the second change")  # for the first one's audit lock (`lock_waits`)
            assert not second.done()
        lost = second.result(timeout=30)
    finally:
        executor.shutdown(wait=True)
    assert (lost["enabled"], lost["set_by"]) == (True, scene.admin.id) == (won["enabled"], won["set_by"])
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.admin.id)]
    assert len(audit_rows(desk, hubleads.AUDIT)) == 1
    assert history(desk.hub.pool, "wg_hub_leads") == []


def _after_the_first_check(monkeypatch: pytest.MonkeyPatch, step: Any, check: str = "require") -> None:
    """Run `step` - committed by connections of its own - once, right after the first call of `rights.<check>` of the
    `hubleads` call under test returned: the moment Review 2 of #3815 named, at which the old order had not read the
    stored row yet. Deterministic: no thread and no timing decides where `step` falls."""
    real = getattr(rights, check)
    done: list[bool] = []

    def checked(*args: Any, **options: Any) -> Any:
        found = real(*args, **options)
        if not done:
            done.append(True)
            step()
        return found

    monkeypatch.setattr(rights, check, checked)


def _remove(ops: Ops, member: str) -> None:
    ops.desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        ops.desk.org,
        member,
    )


def test_a_change_never_answers_a_value_written_after_its_admin_lost_the_right(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3815: admin A passes the check of the right, is removed, admin B switches the setting on, and A puts
    on. Read after the right, the stored row would be B's, never there while A had the right, and A would get it as an
    `unchanged` 200. Read before the right, A's stored row is off: A goes on to the audit lock, the second check finds
    A removed and refuses, and only B's change is written and audited."""
    desk, scene = ops.desk, ops.scene
    desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", desk.org, scene.writer.id
    )

    def removed_then_switched_on() -> None:
        _remove(ops, scene.admin.id)
        assert _change(ops, scene.writer.id)["enabled"] is True

    with ops.hub.pool.connection() as connection, connection.transaction():
        _after_the_first_check(monkeypatch, removed_then_switched_on)
        now = ops.hub.app.state.hub.clock()
        with pytest.raises(HubError) as refused:
            hubleads.put(connection, UUID(scene.admin.id), UUID(desk.wg), enabled=True, now=now)
    assert refused.value.code == "forbidden"
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.writer.id)]
    assert [str(row[1]) for row in audit_rows(desk, hubleads.AUDIT)] == [scene.writer.id]


def test_a_change_never_answers_a_value_written_before_its_workgroup_was_archived_after_the_check(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archived state in the same place: admin A's checks find the workgroup not archived, then admin B switches the
    setting on and the workgroup is archived. Read after the checks, the stored row would be B's, and A would get it as
    an `unchanged` 200 for a workgroup archived by then. Read before them, A's stored row is off: A goes on to the audit
    lock, the second check finds the workgroup archived and refuses, and only B's change is written and audited."""
    desk, scene = ops.desk, ops.scene
    desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", desk.org, scene.writer.id
    )

    def switched_on_then_archived() -> None:
        assert _change(ops, scene.writer.id)["enabled"] is True
        desk.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", desk.wg)

    with ops.hub.pool.connection() as connection, connection.transaction():
        _after_the_first_check(monkeypatch, switched_on_then_archived, "wg_archived")
        now = ops.hub.app.state.hub.clock()
        with pytest.raises(HubError) as refused:
            hubleads.put(connection, UUID(scene.admin.id), UUID(desk.wg), enabled=True, now=now)
    assert refused.value.code == "forbidden"
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.writer.id)]
    assert [str(row[1]) for row in audit_rows(desk, hubleads.AUDIT)] == [scene.writer.id]


def test_a_read_never_answers_a_value_written_after_its_reader_lost_the_right(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same order for `GET`: the reader passes the check of the right, is removed, the admin switches the setting
    on. Read after the right, the answer would be the admin's value, written once the reader had no right; read before
    it, the answer is the setting as it was before the right was checked, the default."""
    desk, scene = ops.desk, ops.scene

    def removed_then_switched_on() -> None:
        _remove(ops, scene.reader.id)
        assert _change(ops, scene.admin.id)["enabled"] is True

    with ops.hub.pool.connection() as connection, connection.transaction():
        _after_the_first_check(monkeypatch, removed_then_switched_on)
        read = hubleads.answer(connection, UUID(scene.reader.id), UUID(desk.wg))
    assert read == DEFAULT
    assert _rows(ops) == [(desk.wg, desk.org, True, scene.admin.id)]


def test_a_session_reads_it_and_only_the_hosted_orchestrator_sets_it(ops: Ops) -> None:
    """ADR-098 section 3 and ADR-1528: an agent that acts as a session is refused `mode_needs_instruction`, also for an
    admin; the admin's hosted orchestrator sets it for its admin."""
    _task, session = ops.session()
    agent = _session_agent(ops, session)
    assert error(agent.get(_path(ops))) == (200, DEFAULT)
    assert _put(ops, True, actor=agent) == (403, {"error": "mode_needs_instruction"})
    assert _rows(ops) == []
    ops.desk.execute(
        "UPDATE hub.task SET agent_profile = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        Jsonb(BUILTIN[ORCHESTRATOR].as_json()),
        session,
    )
    status, body = _put(ops, True, actor=agent)
    assert (status, body["enabled"], body["set_by"]) == (200, True, ops.scene.admin.id)
    assert [str(row[1]) for row in audit_rows(ops.desk, hubleads.AUDIT)] == [ops.scene.admin.id]


# ------------------------------------------------------------------------------------------------- the readers


def _pulled(ops: Ops, task: str, name: str) -> None:
    """The task's open pull request `NUMBER` in a listed repository `name` of its own, linked by its title: `_tied`
    names one repository for every task, and a second task of a test with the same pull request would be no other."""
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
        name,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        task,
    )
    _pull(ops, task, repo=repo)


def test_the_hub_enrols_only_the_tasks_of_a_workgroup_that_leads(ops: Ops) -> None:
    """One pass, one workgroup on and one off: only the task of the one on gets the mode. Switched off, the hub enrols
    no further task, and the mode it switched on stays."""
    led, _led_session = ops.session()
    _pull(ops, led)
    left, _left_session = ops.session()
    _pulled(ops, left, "invented-org/invented-left")
    other = new_id()  # a second workgroup of the organization
    ops.desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, ops.desk.org
    )
    ops.desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", other, left)
    assert (_wanted(ops), _enrol(ops)) == ([], 0)  # no workgroup leads: the default
    lead(ops.desk)
    lead(ops.desk, wg=other, enabled=False)
    assert _wanted(ops) == [UUID(led)]
    assert _enrol(ops) == 1
    assert (_modes(ops, led), _modes(ops, left)) == ([("coordinator", "on", "hub")], [])
    lead(ops.desk, wg=other)
    assert _wanted(ops) == [UUID(left)]  # the other workgroup on: its task is wanted as well
    lead(ops.desk, wg=other, enabled=False)
    lead(ops.desk, enabled=False)
    later, _later_session = ops.session()
    _pulled(ops, later, "invented-org/invented-later")
    assert (_wanted(ops), _enrol(ops)) == ([], 0)
    assert _modes(ops, led) == [("coordinator", "on", "hub")]  # a mode the hub switched on stays on
    assert _modes(ops, later) == []


def test_a_task_held_or_no_longer_wanted_is_left_for_the_next_pass(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`enrol._switch_on` reads the task again under its row: a task no longer wanted, a switch that changes nothing (no
    announcement) and a row another transaction holds (`LockNotAvailable`) switch nothing on, and the next pass does."""
    hub = ops.hub.app.state.hub
    context = SimpleNamespace(pool=ops.hub.pool, clock=hub.clock, config=hub.config)
    mode = cast(Mode, catalog.find(store.MODE, False))
    task, _session_id = ops.session()
    _pull(ops, task)
    assert enrol._switch_on(context, UUID(task), mode, Effects()) is False  # the workgroup leads no pull request
    lead(ops.desk)
    with monkeypatch.context() as patched:
        patched.setattr(mode_store, "switch_on", lambda *_args, **_options: (None, False))
        patched.setattr(mode_choice, "announce", lambda *_args: pytest.fail("announced without a change"))
        assert enrol._switch_on(context, UUID(task), mode, Effects()) is False
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (UUID(task),))
        assert _enrol(ops) == 0  # held: left for the next pass
    assert _modes(ops, task) == []
    assert _enrol(ops) == 1
    assert _modes(ops, task) == [("coordinator", "on", "hub")]


def test_a_decision_reads_the_setting_of_the_task_s_workgroup_once(ops: Ops) -> None:
    """`store.STEP_ROW`: the setting comes with the mode's row and holds for the whole decision (`Order.leads`)."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")

    def setting() -> bool:
        with transaction(ops.hub.pool) as connection:
            row = connection.execute(store.STEP_ROW, (UUID(task), store.MODE)).fetchone()
        assert row is not None
        return bool(row[7])

    assert setting() is False
    _sweep(ops, _now(ops))
    off = _state(ops, task).order
    assert off is not None
    assert off.leads is False
    lead(ops.desk)
    assert setting() is True
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = NULL WHERE task_id = %s", task)
    _sweep(ops, _now(ops))
    on = _state(ops, task).order
    assert on is not None
    assert on.leads is True


def test_auto_fix_leaves_a_conflict_to_the_machine_only_while_the_workgroup_leads(ops: Ops) -> None:
    """`store.leading` (`agent_hub.autofix.store._led`): the task in the mode and its pull request driven, the setting
    decides."""
    task, _session_id = _on(ops)
    repo = _pull(ops, task)
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)

    def leading() -> bool:
        with transaction(ops.hub.pool) as connection:
            return store.leading(connection, UUID(task), pull_id)

    lead(ops.desk)
    _sweep(ops, _now(ops))
    assert leading()
    lead(ops.desk, enabled=False)
    assert not leading()
    lead(ops.desk, wg=new_id())  # another workgroup's setting counts for nothing here
    assert not leading()


def test_a_conflict_the_machine_ordered_while_leading_is_never_ordered_again_by_auto_fix(ops: Ops) -> None:
    """`store.leading` (`machine.conflict_ordered_led`): the machine orders the conflict of the head while the hub
    leads, the setting goes off before auto-fix's next decision, and auto-fix still leaves that conflict alone. A
    conflict job of a machine that never led, a task whose mode is off and a new head are auto-fix's, as before."""
    task, session = _on(ops)
    repo = _pull(ops, task, mergeable="conflict", mergeable_head_sha=HEAD, mergeable_current=True)
    _session(ops, session, "idle")
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)

    def leading() -> bool:
        with transaction(ops.hub.pool) as connection:
            return store.leading(connection, UUID(task), pull_id)

    lead(ops.desk)
    _sweep(ops, _now(ops))
    ordered = _state(ops, task)
    assert ordered.order is not None
    assert (ordered.order.kind, ordered.order.leads, ordered.conflict_given) == ("conflict", True, True)
    lead(ops.desk, enabled=False)  # switched off between the machine's order and auto-fix's next decision
    assert leading()
    kept = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)[0][0]
    never = {**kept, "conflict_given": False, "order": {**kept["order"], "leads": False}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(never), task)
    assert not leading()  # a conflict job of a machine that never led: auto-fix's after its wait, as before
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(kept), task)
    assert leading()
    ops.desk.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", task)
    assert not leading()  # the mode off: as before
    ops.desk.execute("UPDATE hub.task_mode SET state = 'on' WHERE task_id = %s", task)
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE id = %s", "f" * 40, pull_id)
    assert not leading()  # a new head is a new conflict of a workgroup that is off: auto-fix's
