"""U-HUB-automation-versions (ADR-906 section 8; the version of `PUT /v1/orgs/{org}/rules/{rule}`): a save names the
version it replaces (`expected_version`, the convention of the workflows and boards), another stored version is
`409 version_conflict` with the stored one and writes nothing, a save without it keeps the behaviour of before; of two
saves of one version at once exactly one is written; and the job reads a rule whole while it is saved."""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automation import catalog, store
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from tests.platform.hub.automation.support import capture, ok, rule, run, save, spec, task_row
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

DONE = {"kind": "status", "status": "completed"}
THREE = {"kind": "field", "field": "points", "value": 3}
FIVE = {"kind": "field", "field": "points", "value": 5}


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def _stored(desk: Desk, rule_id: str) -> tuple[Any, ...]:
    return tuple(desk.rows("SELECT version, actions, state FROM hub.automation_rule WHERE id = %s", rule_id)[0])


def _saves(desk: Desk, rule_id: str) -> int:
    found = desk.rows("SELECT count(*) FROM hub.audit WHERE target_id = %s AND action = 'rule.put'", rule_id)
    return int(found[0][0])


def test_a_save_names_the_version_it_replaces(desk: Desk) -> None:
    admin = desk.scene.admin.browser
    rule_id = new_id()
    path = f"/v1/orgs/{desk.org}/rules/{rule_id}"
    # a new rule: 0, never another number
    assert _refusal(save(desk, {**spec("task_created", DONE), "expected_version": 1}, rule=rule_id)) == (
        409,
        "version_conflict",
        {"expected": 0},
    )
    assert desk.rows("SELECT count(*) FROM hub.automation_rule WHERE id = %s", rule_id) == [(0,)]
    created = ok(save(desk, {**spec("task_created", DONE), "expected_version": 0}, rule=rule_id))["rule"]
    assert created["version"] == 1
    changed = ok(save(desk, {**spec("task_created", THREE), "expected_version": 1}, rule=rule_id))["rule"]
    assert changed["version"] == 2
    # a save over the version it read: refused with the stored one, nothing of it written or audited
    stale = save(desk, {**spec("task_created", FIVE), "expected_version": 1}, rule=rule_id)
    assert _refusal(stale) == (409, "version_conflict", {"expected": 2})
    assert _stored(desk, rule_id) == (2, [THREE], "enabled")
    assert _saves(desk, rule_id) == 2
    # the stored rule again with its version changes nothing; the version stays
    assert ok(save(desk, {**spec("task_created", THREE), "expected_version": 2}, rule=rule_id))["rule"]["version"] == 2
    assert _saves(desk, rule_id) == 2
    # a save without the version is the save of before (a client of before the version)
    assert ok(save(desk, spec("task_created", FIVE), rule=rule_id))["rule"]["version"] == 3
    assert ok(admin.get(path))["rule"]["version"] == 3
    # the version is checked before the state: an archived rule of the version read is still refused for its state
    assert admin.post(f"{path}/archive", json={}).status_code == 200
    assert _refusal(save(desk, {**spec("task_created", DONE), "expected_version": 2}, rule=rule_id)) == (
        409,
        "version_conflict",
        {"expected": 3},
    )
    assert _refusal(save(desk, {**spec("task_created", DONE), "expected_version": 3}, rule=rule_id))[:2] == (
        409,
        "conflict",
    )
    assert _stored(desk, rule_id) == (3, [FIVE], "archived")


def test_a_stale_save_learns_of_its_version_before_its_names(desk: Desk) -> None:
    """The version is checked before the topic and the people a save names: a save over a version it did not read is
    `409 version_conflict` with the stored version, also when it names a person who left the organization or a topic
    the organization does not know - the caller learns first that its copy is stale. With the stored version the same
    save is refused at the name's pointer. Nothing of either is written or audited."""
    former = desk.scene.reader.id
    rule_id = rule(desk, spec("task_created", {"kind": "assign", "to": former}))
    assert ok(save(desk, {**spec("task_created", THREE), "expected_version": 1}, rule=rule_id))["rule"]["version"] == 2
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = 999 WHERE org_id = %s AND principal_id = %s", desk.org, former
    )
    names_former = {**spec("task_created", {"kind": "assign", "to": former}), "expected_version": 1}
    assert _refusal(save(desk, names_former, rule=rule_id)) == (409, "version_conflict", {"expected": 2})
    unknown_topic = {**spec("task_created", THREE, topic=new_id()), "expected_version": 1}
    assert _refusal(save(desk, unknown_topic, rule=rule_id)) == (409, "version_conflict", {"expected": 2})
    assert _refusal(save(desk, {**names_former, "expected_version": 2}, rule=rule_id)) == (
        400,
        "request_invalid",
        {"pointers": ["/actions/0/to"]},
    )
    assert _refusal(save(desk, {**unknown_topic, "expected_version": 2}, rule=rule_id)) == (
        400,
        "request_invalid",
        {"pointers": ["/topic_id"]},
    )
    assert _stored(desk, rule_id) == (2, [THREE], "enabled")
    assert _saves(desk, rule_id) == 2


@pytest.mark.parametrize("version", [-1, 1_000_001, 2**31, "1", 1.5, True, None])
def test_a_version_out_of_form_is_refused(desk: Desk, version: Any) -> None:
    """Out of the contract's form, also an explicit `null`: the field is left out for a save without the check, and
    `null` is no version (`org-rule-put.request.json` takes an integer when the field is there)."""
    body = {**spec("task_created", DONE), "expected_version": version}
    response = save(desk, body, extensions={"contract": False})
    assert _refusal(response) == (400, "request_invalid", {"pointers": ["/expected_version"]})


def test_two_saves_of_one_version_at_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two saves that read version 1: the first holds the organization's configuration lock until the second waits for
    it, then writes version 2; the second then finds version 2 and is refused. Exactly one is written, the other leaves
    nothing behind - no row, no audit row, no half of its actions."""
    rule_id = rule(desk, spec("task_created", DONE))
    admin, org = UUID(desk.scene.admin.id), UUID(desk.org)
    entered = threading.Event()
    original = store._check_names

    def waiting() -> bool:
        found = desk.rows(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
        )
        return bool(found[0][0])

    def check(connection: Any, held_org: Any, held_topic: Any, held_spec: Any) -> None:
        original(connection, held_org, held_topic, held_spec)
        if threading.current_thread().name == "first":
            entered.set()
            deadline = time.monotonic() + 20
            while not waiting() and time.monotonic() < deadline:
                time.sleep(0.002)

    monkeypatch.setattr(store, "_check_names", check)
    results: dict[str, Any] = {}

    def put(actions: dict[str, Any]) -> None:
        name = threading.current_thread().name
        parsed = catalog.parse(spec("task_created", actions))
        try:
            with transaction(desk.hub.pool) as connection:
                store.put_rule(
                    connection,
                    admin,
                    org,
                    UUID(rule_id),
                    topic=None,
                    spec=parsed,
                    enabled=True,
                    now=desk.hub.clock(),
                    expected_version=1,
                )
            results[name] = "saved"
        except HubError as error:
            results[name] = (error.code, error.detail)

    threads = [
        threading.Thread(target=put, args=(THREE,), name="first"),
        threading.Thread(target=put, args=(FIVE,), name="second"),
    ]
    threads[0].start()
    assert entered.wait(20)
    threads[1].start()
    for thread in threads:
        thread.join(60)
    assert results == {"first": "saved", "second": ("version_conflict", {"expected": 2})}
    assert _stored(desk, rule_id) == (2, [THREE], "enabled")
    assert _saves(desk, rule_id) == 2


def test_the_job_reads_a_rule_whole_while_it_is_saved(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A save holds the rule's row and the organization's configuration lock while it writes; the job reads the rule
    without waiting for either and runs the version it finds whole - the stored one until the save commits, the saved
    one after it, never the one in between."""
    rule_id = rule(desk, spec("task_created", THREE))
    before = capture(desk)
    admin, org = UUID(desk.scene.admin.id), UUID(desk.org)
    entered, released = threading.Event(), threading.Event()
    waited: list[bool] = []
    original = store._org_audit

    def audit(*args: Any, **kwargs: Any) -> int:
        # the save has read and locked the rule and checked its version; it holds on before it writes anything
        entered.set()
        waited.append(released.wait(20))
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "_org_audit", audit)
    results: list[Any] = []

    def put() -> None:
        with transaction(desk.hub.pool) as connection:
            results.append(
                store.put_rule(
                    connection,
                    admin,
                    org,
                    UUID(rule_id),
                    topic=None,
                    spec=catalog.parse(spec("task_created", FIVE)),
                    enabled=True,
                    now=desk.hub.clock(),
                    expected_version=1,
                )["rule"]["version"]
            )

    saver = threading.Thread(target=put, name="saver")
    saver.start()
    assert entered.wait(20)
    started = time.monotonic()
    run(desk)
    took = time.monotonic() - started
    released.set()
    saver.join(60)
    # the job did not wait for the save, and ran the stored version whole
    assert (waited, took < 10) == ([True], True)
    assert task_row(desk, before)["points"] == 3
    assert desk.rows("SELECT rule_version FROM hub.automation_run WHERE task_id = %s", before) == [(1,)]
    assert (results, _stored(desk, rule_id)[:2]) == ([2], (2, [FIVE]))
    # after the commit the job runs the saved version
    after = capture(desk)
    run(desk)
    assert task_row(desk, after)["points"] == 5
    assert desk.rows("SELECT rule_version FROM hub.automation_run WHERE task_id = %s", after) == [(2,)]
    assert desk.rows("SELECT count(*) FROM hub.automation_run WHERE task_id = %s", before) == [(1,)]
