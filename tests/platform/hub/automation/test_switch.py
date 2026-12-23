"""U-HUB-automation-switch (ADR-906 section 8; `POST /v1/orgs/{org}/rules/{rule}/switch`): the switch of a rule alone,
under the version the caller read - it counts the version and moves the rule's start, keeps the rule's parts and its
saver, re-checks no person the rule names (a rule naming a person who left is switched off and on), runs a rule
switched on as the job runs it, and of a switch and a save of one version at once exactly one is written."""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automation import catalog, store
from agent_hub.boards.store import lock_config as config_lock
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from tests.platform.hub.automation.support import capture, ok, rule, run, runs, save, spec, task_row
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

DONE = {"kind": "status", "status": "completed"}
OFF: dict[str, Any] = {"extensions": {"contract": False}}
HIGHEST = 1_000_000
"""The highest version of a rule: the CHECK `automation_rule_version` of migration `20261219174512_automation_rules`
and `objects.json` (`automation_rule.version`)."""


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def _switch(desk: Desk, rule_id: str, body: dict[str, Any], actor: Any = None, **options: Any) -> Any:
    by = actor or desk.scene.admin
    return by.browser.post(f"/v1/orgs/{desk.org}/rules/{rule_id}/switch", json=body, **options)


def _stored(desk: Desk, rule_id: str) -> tuple[Any, ...]:
    found = desk.rows(
        "SELECT state, version, actions, saved_by::text, saved_at, since_seq FROM hub.automation_rule WHERE id = %s",
        rule_id,
    )
    return tuple(found[0])


def _switches(desk: Desk, rule_id: str) -> list[Any]:
    found = desk.rows(
        "SELECT detail FROM hub.audit WHERE target_id = %s AND action = 'rule.switch' ORDER BY seq", rule_id
    )
    return [row[0] for row in found]


def test_a_switch_changes_the_state_alone(desk: Desk) -> None:
    rule_id = rule(desk, spec("task_created", DONE))
    state, version, actions, saver, saved_at, since = _stored(desk, rule_id)
    assert (state, version) == ("enabled", 1)
    switched = ok(_switch(desk, rule_id, {"enabled": False, "expected_version": 1}))["rule"]
    assert (switched["state"], switched["version"]) == ("disabled", 2)
    after = _stored(desk, rule_id)
    # the parts and the saver stay; the version counts and the rule's start moves to the switch's audit row
    assert after[:5] == ("disabled", 2, actions, saver, saved_at)
    assert after[5] > since
    assert _switches(desk, rule_id) == [{"state": "disabled", "version": 2}]
    # the switch as it stands changes nothing and keeps the version
    assert ok(_switch(desk, rule_id, {"enabled": False, "expected_version": 2}))["rule"]["version"] == 2
    assert len(_switches(desk, rule_id)) == 1
    # a switch over the version it read: refused with the stored one, nothing written
    stale = _switch(desk, rule_id, {"enabled": True, "expected_version": 1})
    assert _refusal(stale) == (409, "version_conflict", {"expected": 2})
    assert _stored(desk, rule_id)[:2] == ("disabled", 2)
    assert ok(_switch(desk, rule_id, {"enabled": True, "expected_version": 2}))["rule"]["state"] == "enabled"
    # a save after the switch names the switch's version
    assert _refusal(save(desk, {**spec("task_created", DONE), "expected_version": 2}, rule=rule_id))[:2] == (
        409,
        "version_conflict",
    )
    # the version is checked before the state; an archived rule is not switched; an unknown one is not found
    admin = desk.scene.admin.browser
    assert admin.post(f"/v1/orgs/{desk.org}/rules/{rule_id}/archive", json={}).status_code == 200
    assert _refusal(_switch(desk, rule_id, {"enabled": False, "expected_version": 1})) == (
        409,
        "version_conflict",
        {"expected": 3},
    )
    assert _refusal(_switch(desk, rule_id, {"enabled": False, "expected_version": 3}))[:2] == (409, "conflict")
    assert _refusal(_switch(desk, new_id(), {"enabled": False, "expected_version": 1}))[:2] == (404, "not_found")


def test_only_an_admin_switches_and_the_body_is_closed(desk: Desk) -> None:
    rule_id = rule(desk, spec("task_created", DONE))
    for actor in (desk.scene.writer, desk.scene.reader):
        refused = _switch(desk, rule_id, {"enabled": False, "expected_version": 1}, actor)
        assert _refusal(refused)[:2] == (403, "forbidden")
    for body, pointer in (
        ({"enabled": False}, "/expected_version"),
        ({"enabled": False, "expected_version": 0}, "/expected_version"),
        ({"enabled": False, "expected_version": 2**31}, "/expected_version"),
        # a rule's version is 1 to 1,000,000 (the CHECK `automation_rule_version`, `objects.json`): no higher one
        ({"enabled": False, "expected_version": HIGHEST + 1}, "/expected_version"),
        ({"enabled": "no", "expected_version": 1}, "/enabled"),
        # a key the body does not take: refused as a whole (the hub's pointer of a closed body), nothing of a rule
        ({"enabled": False, "expected_version": 1, "actions": []}, ""),
    ):
        refused = _switch(desk, rule_id, body, **OFF)
        assert _refusal(refused) == (400, "request_invalid", {"pointers": [pointer]}), body
    assert _stored(desk, rule_id)[:2] == ("enabled", 1)


def test_a_rule_at_the_highest_version_is_changed_no_more(desk: Desk) -> None:
    """A rule's version is 1 to `HIGHEST` (1,000,000, the CHECK `automation_rule_version` of the shipped
    migration). At that version a changing switch and a changing save are `409 conflict` with the reason
    `version_exhausted`, before any audit row or update - never the database's refusal of the next version; a switch
    and a save that change nothing still answer the rule as it is."""
    rule_id = rule(desk, spec("task_created", DONE))
    top = HIGHEST
    desk.execute("UPDATE hub.automation_rule SET version = %s WHERE id = %s", top, rule_id)
    stored, audited = _stored(desk, rule_id), len(_switches(desk, rule_id))
    exhausted = (409, "conflict", {"reason": "version_exhausted"})
    assert _refusal(_switch(desk, rule_id, {"enabled": False, "expected_version": top})) == exhausted
    assert _refusal(save(desk, {**spec("task_created", {"kind": "offer"}), "expected_version": top}, rule=rule_id)) == (
        exhausted
    )
    # without a version the save of before is refused the same way
    assert _refusal(save(desk, spec("task_created", {"kind": "offer"}), rule=rule_id)) == exhausted
    assert (_stored(desk, rule_id), len(_switches(desk, rule_id))) == (stored, audited)
    # what changes nothing is answered as before, at the highest version too
    assert ok(_switch(desk, rule_id, {"enabled": True, "expected_version": top}))["rule"]["version"] == top
    assert ok(save(desk, {**spec("task_created", DONE), "expected_version": top}, rule=rule_id))["rule"]["version"] == (
        top
    )
    assert _stored(desk, rule_id) == stored


def test_a_rule_naming_a_person_who_left_is_switched_off_and_on(desk: Desk) -> None:
    """The reader is named by the rule, then leaves the organization: a save of the rule is refused at the person's
    pointer (every save re-checks the people), the switch is not. Switched on, the rule runs as the job runs it: the
    assignment to the person who left is refused at its action and the run is recorded `skipped`."""
    scene = desk.scene
    former = scene.reader.id
    rule_id = rule(desk, spec("task_created", {"kind": "assign", "to": former}, {"kind": "notify", "to": former}))
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = 999 WHERE org_id = %s AND principal_id = %s", desk.org, former
    )
    resaved = save(desk, {**spec("task_created", {"kind": "assign", "to": former}), "enabled": False}, rule=rule_id)
    assert _refusal(resaved) == (400, "request_invalid", {"pointers": ["/actions/0/to"]})
    off = ok(_switch(desk, rule_id, {"enabled": False, "expected_version": 1}))["rule"]
    assert (off["state"], off["version"]) == ("disabled", 2)
    before = capture(desk)
    run(desk)
    assert runs(desk, before) == []
    on = ok(_switch(desk, rule_id, {"enabled": True, "expected_version": 2}))["rule"]
    assert (on["state"], on["version"]) == ("enabled", 3)
    # the task captured while the rule was off is not acted on: a rule switched on acts on later events only
    run(desk)
    assert runs(desk, before) == []
    after = capture(desk)
    run(desk)
    assert runs(desk, after) == [(rule_id, "skipped", 0)]
    assert task_row(desk, after)["assignee_id"] is None


def test_a_switch_and_a_save_of_one_version_at_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A switch and a save that read version 1: whichever takes the organization's configuration lock first holds it
    until the other waits for it, then writes version 2; the other finds version 2 and is refused. Exactly one is
    written, the other leaves nothing behind - no audit row, no change of the row."""
    admin, org = UUID(desk.scene.admin.id), UUID(desk.org)
    original = config_lock

    def waiting() -> bool:
        found = desk.rows(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
        )
        return bool(found[0][0])

    def locked(connection: Any, held: Any) -> None:
        original(connection, held)
        if threading.current_thread().name == "first":
            deadline = time.monotonic() + 20
            while not waiting() and time.monotonic() < deadline:
                time.sleep(0.002)

    monkeypatch.setattr(store, "lock_config", locked)
    for first_is in ("switch", "save"):
        rule_id = rule(desk, spec("task_created", DONE))
        results: dict[str, Any] = {}
        entered = threading.Event()

        def act(
            kind: str,
            rule_id: str = rule_id,
            results: dict[str, Any] = results,
            entered: threading.Event = entered,
        ) -> None:
            name = threading.current_thread().name
            if name == "first":
                entered.set()
            try:
                with transaction(desk.hub.pool) as connection:
                    if kind == "switch":
                        store.switch_rule(
                            connection, admin, org, UUID(rule_id), enabled=False, expected_version=1,
                            now=desk.hub.clock(),
                        )  # fmt: skip
                    else:
                        store.put_rule(
                            connection, admin, org, UUID(rule_id), topic=None,
                            spec=catalog.parse(spec("task_created", {"kind": "offer"})), enabled=True,
                            now=desk.hub.clock(), expected_version=1,
                        )  # fmt: skip
                results[kind] = "written"
            except HubError as error:
                results[kind] = (error.code, error.detail)

        second_is = "save" if first_is == "switch" else "switch"
        first = threading.Thread(target=act, args=(first_is,), name="first")
        second = threading.Thread(target=act, args=(second_is,), name="second")
        first.start()
        assert entered.wait(20)
        time.sleep(0.05)
        second.start()
        first.join(60)
        second.join(60)
        assert results == {first_is: "written", second_is: ("version_conflict", {"expected": 2})}, first_is
        state, version, actions, *_ = _stored(desk, rule_id)
        if first_is == "switch":
            assert (state, version, actions) == ("disabled", 2, [DONE])
            assert len(_switches(desk, rule_id)) == 1
        else:
            assert (state, version, actions) == ("enabled", 2, [{"kind": "offer"}])
            assert _switches(desk, rule_id) == []
