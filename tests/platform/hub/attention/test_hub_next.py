"""What the hub does next with a task (ADR-4783), as a pure function of the facts and the state word: every record of
every category has one, also a reason a later release adds; and the state word the clients show follows it."""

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
    served,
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
        (Attention("needs_decision", "merge"), "idle", True, "person"),
        # the owner may choose DFX access, and without a choice the task goes on when the quota is back
        (Attention("needs_decision", "quota_choice", wait_until=AT), "idle", True, "continues"),
        # a stuck task needs somebody; its open pull request does not hide that
        (Attention("blocked", "session_failed"), "failed", False, "person"),
        (Attention("blocked", "session_failed"), "failed", True, "person"),
        (Attention("blocked", "model_refused"), "idle", False, "person"),
        (Attention("blocked", "model_refused"), "idle", True, "person"),
        (Attention("done", "pull_checks_red"), "idle", True, "watches_pull"),
        (Attention("done", "pull_hub_merge"), "idle", True, "merges"),
        (Attention("done", "idle"), "idle", False, "nothing"),
        (Attention("done", "unstarted"), "idle", False, "nothing"),
        (Attention("done", "closed"), "closed", False, None),
    ],
)
def test_the_next_step_of_the_hub(record: Attention, task_state: str, pull_open: bool, expected: str | None) -> None:
    assert _next(record, task_state, pull_open=pull_open) == expected


@pytest.mark.parametrize("reason", ["github_wait", "model_retry"])
def test_a_wait_beside_a_running_turn_is_work_and_after_it_a_wait(reason: str) -> None:
    record = Attention("working", reason, wait_until=AT)
    for main, subagent, step, word in (
        (True, False, "works", "working"),
        (False, True, "works", "working"),
        (False, False, "continues", "paused"),
    ):
        inputs = Inputs("working", None, main_id=MAIN, main_working=main, subagent_working=subagent)
        assert hub_next(inputs, record) == step
        shown = served("working", reason, owner=MAIN, ref_id=None, hub_next=step)
        assert (shown["agent_state"], shown["since_kind"]) == (word, word)


def test_the_next_step_changes_no_word_outside_a_wait() -> None:
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in reasons:
            if reason in ("github_wait", "model_retry"):
                continue
            plain = served(category, reason, owner=MAIN, ref_id=None)
            record = _next(Attention(category, reason))
            assert served(category, reason, owner=MAIN, ref_id=None, hub_next=record) == plain, (category, reason)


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
                    # a derived record says unknown only where its own category says that nobody knows
                    assert (found == HUB_UNKNOWN) == (category == "unknown"), (category, reason)


def test_the_reasons_that_name_no_cause_are_reasons_of_a_resting_task() -> None:
    assert set(CATEGORIES["done"][1]) > UNNAMED_REASONS
