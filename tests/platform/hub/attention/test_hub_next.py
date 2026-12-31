"""What the hub does next with a task (ADR-4783), as a pure function of the facts and the state word: every record of
every category has one, also a reason a later release adds."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from agent_hub.attention.derive import (
    CATEGORIES,
    HUB_NEXT,
    HUB_UNKNOWN,
    UNNAMED_REASONS,
    Attention,
    Inputs,
    hub_next,
)

MAIN = UUID("0190f000-0000-7000-8000-0000000000a1")
AT = datetime(2026, 12, 31, 12, tzinfo=UTC)
OBJECTS = Path(__file__).resolve().parents[4] / "contracts/api/objects.json"


def _next(record: Attention, task_state: str = "idle", *, pull_open: bool = False) -> str | None:
    return hub_next(Inputs(task_state, None, main_id=MAIN, pull_open=pull_open), record)


@pytest.mark.parametrize(
    ("record", "task_state", "pull_open", "expected"),
    [
        (Attention("working", "working"), "working", True, "works"),
        (Attention("working", "subagents"), "working", False, "works"),
        (Attention("working", "queued"), "scheduling", False, "continues"),
        # it waits for GitHub's quota until a known time: no work
        (Attention("working", "github_wait", wait_until=AT), "working", False, "continues"),
        (Attention("working", "model_retry", wait_until=AT), "idle", True, "continues"),
        (Attention("blocked", "quota_wait"), "idle", False, "continues"),
        (Attention("blocked", "urgency_hold"), "idle", False, "continues"),
        # the scheduler takes the task to another device by itself
        (Attention("blocked", "device_failed"), "scheduling", False, "continues"),
        (Attention("blocked", "device_unreachable"), "scheduling", False, "continues"),
        # a person decides first, whatever else is known
        (Attention("needs_decision", "device_missing"), "scheduling", False, "person"),
        (Attention("needs_decision", "quota_choice", wait_until=AT), "idle", True, "person"),
        (Attention("needs_decision", "merge"), "idle", True, "person"),
        (Attention("blocked", "session_failed"), "failed", False, "person"),
        (Attention("blocked", "session_failed"), "failed", True, "watches_pull"),
        (Attention("blocked", "model_refused"), "idle", False, "nothing"),
        (Attention("blocked", "model_refused"), "idle", True, "watches_pull"),
        (Attention("done", "pull_checks_red"), "idle", True, "watches_pull"),
        (Attention("done", "pull_hub_merge"), "idle", True, "merges"),
        (Attention("done", "idle"), "idle", False, "nothing"),
        (Attention("done", "unstarted"), "idle", False, "nothing"),
        (Attention("done", "closed"), "closed", False, None),
    ],
)
def test_the_next_step_of_the_hub(record: Attention, task_state: str, pull_open: bool, expected: str | None) -> None:
    assert _next(record, task_state, pull_open=pull_open) == expected


def test_every_reason_also_a_later_one_has_a_next_step_the_contract_lists() -> None:
    row = json.loads(OBJECTS.read_text())["$defs"]["attention_row"]["properties"]["hub_next"]
    assert tuple(row["anyOf"][0]["enum"]) == HUB_NEXT
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in (*reasons, "a_later_reason"):
            for pull_open in (False, True):
                found = _next(Attention(category, reason), pull_open=pull_open)
                if reason == "closed":
                    assert found is None
                else:
                    assert found in HUB_NEXT
                    assert found != HUB_UNKNOWN, (category, reason)  # only an underived record says unknown


def test_the_reasons_that_name_no_cause_are_reasons_of_a_resting_task() -> None:
    assert set(CATEGORIES["done"][1]) > UNNAMED_REASONS
