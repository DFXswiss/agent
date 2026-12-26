"""U-RUN-rules: the runner carries the hub's switches of the review records to its guests
(docs/platform/pull-request-records.md, "The one activation"; `agent_runner.rules.switches`).

The device state names each switch as a boolean of its `limits`; the runner keeps those that are exactly true and names
them in `harness.rule_switches` of every session start whose guest has the change RECORDS-RULES. It holds no switch of
its own: absent, false or any other value is off, and with no switch on the request stays the one before the change.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import harness
from agent_runner.rules import session_request, switches
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sessions.records import LocalSession

ALL_ON = dict.fromkeys(sorted(harness.RULE_SWITCHES), True)


@pytest.fixture(autouse=True)
def _no_switch() -> Any:
    switches.forget()
    yield
    switches.forget()


def session(depth: int = 0) -> LocalSession:
    return LocalSession(
        id="0193000b-0000-7000-8000-000000000001",
        task_id="0193000b-0000-7000-8000-000000000002",
        org_id="0193000b-0000-7000-8000-000000000003",
        wg_id="0193000b-0000-7000-8000-000000000005",
        vm_id="vm-00000001",
        parent_id=None if depth == 0 else "0193000b-0000-7000-8000-000000000009",
        depth=depth,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id=None,
        created_at=datetime(2026, 12, 23, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def test_only_values_that_are_exactly_true_count() -> None:
    """A switch is on only while the device state names it `true`; any other value of it, and every other field of
    `limits`, is off or ignored."""
    limits = {
        "pull_records": True,
        "finding_classes": 1,  # not the boolean true
        "task_todos": "true",
        "records_decide": False,
        "work_through": True,  # no switch of the rules
    }
    switches.take({"limits": limits})
    assert switches.held() == frozenset({"pull_records"})
    switches.take({"limits": ALL_ON})
    assert switches.held() == harness.RULE_SWITCHES


@pytest.mark.parametrize(
    "desired",
    [{}, {"limits": None}, {"limits": []}, {"limits": {}}, {"limits": dict.fromkeys(ALL_ON, False)}],
    ids=["no-limits", "limits-null", "limits-list", "limits-empty", "all-false"],
)
def test_absent_or_false_switches_are_off(desired: dict[str, Any]) -> None:
    """An older hub names none of the switches: each is off, also after a device state that had them on."""
    switches.take({"limits": ALL_ON})
    switches.take(desired)
    assert switches.held() == frozenset()


def test_no_device_state_changes_nothing() -> None:
    """`take(None)` (no device state fetched) keeps the switches of the newest one."""
    switches.take({"limits": {"records_decide": True}})
    switches.take(None)
    assert switches.held() == frozenset({"records_decide"})
    switches.forget()
    assert switches.held() == frozenset()


def _guest(monkeypatch: pytest.MonkeyPatch, current: bool) -> list[str]:
    asked: list[str] = []

    async def current_guest(_pool: Any, vm: str | None, feature: Any) -> bool:
        assert vm == "vm-00000001"
        asked.append(feature.name)
        return current

    monkeypatch.setattr(switches, "current_guest", current_guest)
    return asked


@pytest.mark.parametrize("depth", [0, 1], ids=["main", "subagent"])
def test_the_switches_go_sorted_with_every_session_of_a_guest_that_renders_them(
    monkeypatch: pytest.MonkeyPatch, depth: int
) -> None:
    """A main session and a subagent alike get the switches that are on, sorted, in `harness.rule_switches`; the rest of
    the request stays as it is."""
    asked = _guest(monkeypatch, True)
    switches.take({"limits": {"task_todos": True, "finding_classes": True}})
    request: dict[str, Any] = {"harness": {"context_markdown": "# Context"}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(depth), request))
    assert request == {"harness": {"context_markdown": "# Context", switches.FIELD: ["finding_classes", "task_todos"]}}
    assert asked == ["RECORDS-RULES"]


def test_an_older_guest_gets_no_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """A guest without the change RECORDS-RULES refuses the field (its contract is closed): it gets none and keeps the
    rules of its own image."""
    asked = _guest(monkeypatch, False)
    switches.take({"limits": ALL_ON})
    request: dict[str, Any] = {"harness": {"context_markdown": "# Context"}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {"context_markdown": "# Context"}}
    assert asked == ["RECORDS-RULES"]


@pytest.mark.parametrize(
    ("others", "renders", "expected"),
    [
        (["pull_records"], False, {switches.FIELD: ["pull_records"]}),
        (["pull_records"], True, {switches.FIELD: ["pull_records", switches.ALL]}),
        ([], False, {}),
    ],
    ids=["records-rules-only", "records-all-rules", "the-only-switch-left-out"],
)
def test_the_switch_of_every_repository_goes_only_to_a_guest_that_renders_it(
    monkeypatch: pytest.MonkeyPatch, others: list[str], renders: bool, expected: dict[str, list[str]]
) -> None:
    """`pull_records_all_repositories` goes only to a guest with the change RECORDS-ALL-RULES; a guest with only
    RECORDS-RULES gets the other switches that are on and keeps that block off (its contract's enum lacks the name),
    and no field when it was the only switch on."""
    asked: list[str] = []

    async def current_guest(_pool: Any, vm: str | None, feature: Any) -> bool:
        assert vm == "vm-00000001"
        asked.append(feature.name)
        return feature.name == "RECORDS-RULES" or renders

    monkeypatch.setattr(switches, "current_guest", current_guest)
    switches.take({"limits": dict.fromkeys([*others, switches.ALL], True)})
    request: dict[str, Any] = {"harness": {}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": expected}
    assert asked == ["RECORDS-RULES", "RECORDS-ALL-RULES"]


@pytest.mark.parametrize(
    ("renders", "expected"),
    [(False, ["records_decide"]), (True, ["hub_self_merge", "records_decide"])],
    ids=["older-guest", "self-merge-rules"],
)
def test_the_switch_of_the_hub_s_own_merge_goes_only_to_a_guest_that_renders_it(
    monkeypatch: pytest.MonkeyPatch, renders: bool, expected: list[str]
) -> None:
    """`hub_self_merge` goes only to a guest with the change SELF-MERGE-RULES; a guest without it gets the other
    switches that are on and keeps that block off (its contract's enum lacks the name)."""
    asked: list[str] = []

    async def current_guest(_pool: Any, vm: str | None, feature: Any) -> bool:
        assert vm == "vm-00000001"
        asked.append(feature.name)
        return feature.name == "RECORDS-RULES" or renders

    monkeypatch.setattr(switches, "current_guest", current_guest)
    switches.take({"limits": {"records_decide": True, switches.SELF_MERGE: True}})
    request: dict[str, Any] = {"harness": {}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {switches.FIELD: expected}}
    assert asked == ["RECORDS-RULES", "SELF-MERGE-RULES"]


@pytest.mark.parametrize(
    ("renders", "expected"),
    [
        (False, ["pull_records", switches.ALL]),
        (True, ["pull_records", switches.ALL, switches.OUTSIDE_HUB]),
    ],
    ids=["older-guest", "outside-hub-rules"],
)
def test_the_switch_of_the_hub_s_own_work_outside_goes_only_to_a_guest_that_renders_it(
    monkeypatch: pytest.MonkeyPatch, renders: bool, expected: list[str]
) -> None:
    """`pull_records_outside_hub` goes only to a guest with the change OUTSIDE-HUB-RULES; a guest without it gets the
    other switches that are on and keeps that block off (its contract's enum lacks the name), so it reads the rules of a
    person's Ready and merge outside the core repositories as before."""
    asked: list[str] = []

    async def current_guest(_pool: Any, vm: str | None, feature: Any) -> bool:
        assert vm == "vm-00000001"
        asked.append(feature.name)
        return feature.name != "OUTSIDE-HUB-RULES" or renders

    monkeypatch.setattr(switches, "current_guest", current_guest)
    switches.take({"limits": {"pull_records": True, switches.ALL: True, switches.OUTSIDE_HUB: True}})
    request: dict[str, Any] = {"harness": {}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {switches.FIELD: expected}}
    assert asked == ["RECORDS-RULES", "RECORDS-ALL-RULES", "OUTSIDE-HUB-RULES"]


def test_without_the_switch_of_the_hub_s_own_work_outside_its_change_is_not_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `pull_records_outside_hub` off the runner asks for no OUTSIDE-HUB-RULES and sends what it sent before."""
    asked = _guest(monkeypatch, True)
    switches.take({"limits": {"pull_records": True, switches.ALL: True, switches.OUTSIDE_HUB: False}})
    request: dict[str, Any] = {"harness": {}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {switches.FIELD: ["pull_records", switches.ALL]}}
    assert asked == ["RECORDS-RULES", "RECORDS-ALL-RULES"]


def test_without_the_switch_of_every_repository_the_newer_change_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """With `pull_records_all_repositories` off the runner asks only for RECORDS-RULES, as before the change."""
    asked = _guest(monkeypatch, True)
    switches.take({"limits": {"pull_records": True}})
    request: dict[str, Any] = {"harness": {}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {switches.FIELD: ["pull_records"]}}
    assert asked == ["RECORDS-RULES"]


def test_no_switch_on_adds_nothing_and_asks_no_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    """With every switch off the request is the one before the change, and the guest's version is not even read."""
    asked = _guest(monkeypatch, True)
    switches.take({"limits": dict.fromkeys(ALL_ON, False)})
    request: dict[str, Any] = {"harness": {"context_markdown": "# Context"}}
    asyncio.run(switches.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {"harness": {"context_markdown": "# Context"}}
    assert asked == []


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    """A resumed session renders its harness anew as well, so the amender runs on a resume too."""
    found = {item.name: item for item in request_amenders()}
    assert found["rules.switches"].amend is switches.amend
    assert found["rules.switches"].on_resume
    assert [item.name for item in session_request.AMENDERS][:2] == ["rules.personal", "rules.switches"]


def test_the_field_names_only_switches_the_guest_contract_knows() -> None:
    """The names the runner sends are those the guest renders and its contract takes (the request's enum); the guest
    renders them into the harness (`tests/platform/guest/sessions/test_routes.py`)."""
    switches.take({"limits": ALL_ON})
    assert switches.held() == harness.RULE_SWITCHES == frozenset(ALL_ON)
