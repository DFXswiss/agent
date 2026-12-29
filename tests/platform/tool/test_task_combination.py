"""U-TOOL (ADR-1027 section 6): `agent-platform task show` names the combination a task is pinned to and, while it
cannot run, the missing part and the step that connects it - the first two as the hub answers them (`combination` of
the task row, `combination_detail` of the session row)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import tasks, window
from agent_platform.diagnose import ACCESS, CONNECT, FOREIGN, OTHERS, REASONS, SERVED, chosen_access, task_next
from tests.platform.kind_cases import each_kind

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"
TASK = json.loads((FIXTURES / "task-get.response" / "valid" / "facts.json").read_text(encoding="utf-8"))
PINNED = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key", "model_id": None}


def test_the_combination_only_for_a_pinned_task() -> None:
    assert tasks.combination_of(TASK["task"]) == {}
    assert tasks.combination_of({**TASK["task"], "combination": PINNED}) == {"combination": PINNED}
    assert tasks.combination_of({**TASK["task"], "combination": None}) == {}


@each_kind()
def test_the_step_of_a_pinned_task_names_the_login_by_its_provider(subscription_kind: str) -> None:
    """No step speaks of a first or second program."""
    family, login = {
        "claude_subscription": ("claude", "the Claude Code login"),
        "openai_subscription": ("openai", "the login of a ChatGPT subscription"),
    }[subscription_kind]
    step = CONNECT[family, "subscription"]
    assert login in step
    assert "agent program" not in step


def test_the_missing_part_only_while_the_hub_names_it() -> None:
    assert "combination_detail" not in (tasks.main_session(TASK) or {})
    failed = copy.deepcopy(TASK)
    failed["sessions"][0]["session"].update(state_reason="combination_unavailable", combination_detail="relay")
    shown = tasks.main_session(failed)
    assert shown is not None
    assert shown["combination_detail"] == "relay"


@pytest.mark.parametrize("reason", ["combination_unavailable", "model_access_unavailable"])
@pytest.mark.parametrize(
    ("family", "kind", "command"),
    [
        ("claude", "subscription", "`agent-platform claude connect`"),
        ("claude", "api_key", "`agent-platform credentials set-api-key`"),
        ("openai", "subscription", "`agent-platform program login`"),
        ("openai", "api_key", "`agent-platform credentials set-api-key --family openai`"),
        ("google", "api_key", None),
    ],
)
def test_the_next_step_connects_the_pinned_access(family: str, kind: str, command: str | None, reason: str) -> None:
    """A task of either agent program that misses its access names the command that connects it, and that it continues
    by itself, whichever reason its session failed with; what no login gives keeps the general step."""
    row: dict[str, Any] = {
        **TASK["task"],
        "state": "failed",
        "state_reason": reason,
        "combination": {**PINNED, "provider_family": family, "access_kind": kind},
    }
    detail = "credential" if reason == "combination_unavailable" else None
    step = task_next(row, {"combination_detail": detail})
    assert step is not None
    if command is None:
        assert step == REASONS["task_failed"]
    else:
        assert command in step
        assert step.endswith("continues by itself.")
    if detail is None:
        assert task_next(row) == step  # this reason needs no detail of the session
    else:
        assert task_next(row, {"combination_detail": "relay"}) == REASONS["task_failed"]
        assert task_next(row) == REASONS["task_failed"]
    # the task's window says the same step
    answer = copy.deepcopy(TASK)
    answer["task"] = {**row, "main_session_id": answer["sessions"][0]["session"]["session_id"]}
    answer["sessions"][0]["session"].update(state_reason=reason, combination_detail=detail)
    assert step in window.situation(answer)


class _Owner:
    """An account whose hub answers the settings `settings`; `asked` counts the reads."""

    def __init__(self, settings: object) -> None:
        self.user_id = TASK["task"]["owner_id"]
        self.settings = settings
        self.asked = 0

    def me(self) -> dict[str, Any]:
        self.asked += 1
        return {"settings": self.settings}


WITHOUT_ACCESS = {**TASK["task"], "state": "failed", "state_reason": "model_access_unavailable", "combination": None}
LOGIN, KEY = "`agent-platform claude connect`", "`agent-platform credentials set-api-key`"


@pytest.mark.parametrize(
    ("preference", "commands", "by_itself"),
    [
        ("auto", {LOGIN, KEY}, True),
        ("subscription", {LOGIN}, True),
        ("api_key", {KEY}, True),
        ("platform", set(), False),
    ],
)
def test_the_next_step_without_a_pin_names_only_what_continues_the_task(
    preference: str, commands: set[str], by_itself: bool
) -> None:
    """The owner's model access decides which login continues the task (`agent_hub.sessions.model_kinds`): no other one
    is promised, and with DFX access alone none is - as the card of the web app says it (`askedAccess`)."""
    owner: Any = _Owner({"model_access": preference})
    step = task_next(WITHOUT_ACCESS, None, chosen_access(owner, WITHOUT_ACCESS))
    assert step == ACCESS[preference]
    assert {command for command in (LOGIN, KEY) if command in step} == commands
    assert ("continues by itself" in step) is by_itself
    assert ("write to the task" in step) is not by_itself
    answer = copy.deepcopy(TASK)
    answer["task"] = WITHOUT_ACCESS
    assert step in window.situation(answer, preference)


@pytest.mark.parametrize("settings", [None, {}, {"model_access": "<script>"}])
def test_settings_the_hub_does_not_name_are_the_default(settings: object) -> None:
    owner: Any = _Owner(settings)
    assert chosen_access(owner, WITHOUT_ACCESS) == "auto"


def test_the_settings_are_read_only_when_the_next_step_depends_on_them() -> None:
    """Neither for a pinned task nor another failure, nor for a task of somebody else, whose choice the hub tells
    nobody: that task waits for its owner."""
    owner: Any = _Owner({"model_access": "subscription"})
    others = {**WITHOUT_ACCESS, "owner_id": "018f0000-0000-7000-8000-00000000dead"}
    rows = [{**WITHOUT_ACCESS, "combination": PINNED}, {**WITHOUT_ACCESS, "state_reason": "oom"}, TASK["task"]]
    assert [chosen_access(owner, row) for row in rows] == [None] * 3
    assert chosen_access(owner, others) == FOREIGN
    assert chosen_access(owner, {**others, "state": "working"}) is None
    assert owner.asked == 0
    assert task_next(others, None, None) == task_next(others, None, FOREIGN) == OTHERS


@each_kind()
@pytest.mark.parametrize("access_kind", ["subscription", "api_key"])
@pytest.mark.parametrize("reason", ["combination_unavailable", "model_access_unavailable"])
def test_a_pinned_task_of_somebody_else_waits_for_its_owner(
    reason: str, access_kind: str, subscription_kind: str
) -> None:
    """Only a login of the task's owner continues it: nobody else is told to connect the pinned access. A missing part
    no login gives keeps the general step for everybody, and an organization's subscriptions their own."""
    family = {"claude_subscription": "claude", "openai_subscription": "openai"}[subscription_kind]
    row = {
        **WITHOUT_ACCESS,
        "owner_id": "018f0000-0000-7000-8000-00000000dead",
        "state_reason": reason,
        "combination": {**PINNED, "provider_family": family, "access_kind": access_kind},
    }
    owner: Any = _Owner({"model_access": "auto"})
    session, access = {"combination_detail": "credential"}, chosen_access(owner, row)
    assert (access, owner.asked) == (FOREIGN, 0)
    assert task_next(row, session, access) == OTHERS
    assert task_next(row, session) == CONNECT[family, access_kind]
    answer = copy.deepcopy(TASK)
    answer["task"] = {**row, "main_session_id": answer["sessions"][0]["session"]["session_id"]}
    answer["sessions"][0]["session"].update(state_reason=reason, **session)
    assert OTHERS in window.situation(answer, access)
    assert task_next({**row, "serving_org_id": TASK["task"]["org_id"]}, session, access) == SERVED
    relayed = {**row, "combination": {**PINNED, "provider_family": "google", "access_kind": "api_key"}}
    assert task_next(relayed, session, access) == REASONS["task_failed"]
    assert task_next({**row, "state_reason": "oom"}, session, access) == REASONS["task_failed"]


@pytest.mark.parametrize("family", [None, "claude", "openai"])
@pytest.mark.parametrize("reason", ["combination_unavailable", "model_access_unavailable"])
def test_the_next_step_of_a_task_an_organization_serves_names_its_subscriptions(
    family: str | None, reason: str
) -> None:
    """No login of the owner continues it, whatever its pin and the owner's choice, which is then not even read."""
    pinned = None if family is None else {**PINNED, "provider_family": family, "access_kind": "subscription"}
    row = {**WITHOUT_ACCESS, "state_reason": reason, "combination": pinned, "serving_org_id": TASK["task"]["org_id"]}
    owner: Any = _Owner({"model_access": "api_key"})
    assert chosen_access(owner, row) is None
    assert owner.asked == 0
    assert task_next(row, {"combination_detail": "credential"}) == SERVED
    assert "subscriptions list" in SERVED
    assert LOGIN not in SERVED
    # another missing part of the combination is no matter of a subscription
    if reason == "combination_unavailable":
        assert task_next(row, {"combination_detail": "relay"}) == REASONS["task_failed"]
