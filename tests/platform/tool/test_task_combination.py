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
from agent_platform.diagnose import CONNECT, FAILED, REASONS, task_next
from tests.platform.kind_cases import each_kind

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"
TASK = json.loads((FIXTURES / "task-get.response" / "valid" / "facts.json").read_text(encoding="utf-8"))
PINNED = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key", "model_id": None}


def test_the_combination_only_for_a_pinned_task() -> None:
    assert tasks.combination_of(TASK["task"]) == {}
    assert tasks.combination_of({**TASK["task"], "combination": PINNED}) == {"combination": PINNED}
    assert tasks.combination_of({**TASK["task"], "combination": None}) == {}


@each_kind()
def test_the_steps_name_the_subscription_by_its_provider(subscription_kind: str) -> None:
    """The general step offers the subscription of every provider, and no step speaks of a first or second program."""
    named, family, command = {
        "claude_subscription": ("a Claude subscription", "claude", "`agent-platform claude connect`"),
        "openai_subscription": ("a ChatGPT subscription", "openai", "`agent-platform program login`"),
    }[subscription_kind]
    assert f"{named} ({command}" in FAILED["model_access_unavailable"]
    for step in (*FAILED.values(), CONNECT[family, "subscription"]):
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
