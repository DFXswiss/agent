"""U-TOOL (ADR-1027 section 6): `agent-platform task show` names the combination a task is pinned to and, while it
cannot run, the missing part - both as the hub answers them (`combination` of the task row, `combination_detail` of the
session row); the tool derives neither."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from agent_platform import tasks

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"
TASK = json.loads((FIXTURES / "task-get.response" / "valid" / "facts.json").read_text(encoding="utf-8"))
PINNED = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key", "model_id": None}


def test_the_combination_only_for_a_pinned_task() -> None:
    assert tasks.combination_of(TASK["task"]) == {}
    assert tasks.combination_of({**TASK["task"], "combination": PINNED}) == {"combination": PINNED}
    assert tasks.combination_of({**TASK["task"], "combination": None}) == {}


def test_the_missing_part_only_while_the_hub_names_it() -> None:
    assert "combination_detail" not in (tasks.main_session(TASK) or {})
    failed = copy.deepcopy(TASK)
    failed["sessions"][0]["session"].update(state_reason="combination_unavailable", combination_detail="relay")
    shown = tasks.main_session(failed)
    assert shown is not None
    assert shown["combination_detail"] == "relay"
