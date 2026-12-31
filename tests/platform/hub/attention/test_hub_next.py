"""What the hub does next with a task (ADR-4783), as a pure function of the facts, the category and the state word: every
record of every category has one, also a reason a later release adds, and it never contradicts what the clients show."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention.derive import (
    CATEGORIES,
    HUB_NEXT,
    OWN_WAITS,
    UNNAMED_REASONS,
    Attention,
    Inputs,
    derive,
    hub_next,
    served,
)

MAIN = UUID("0190f000-0000-7000-8000-0000000000a1")
AT = datetime(2026, 12, 31, 12, tzinfo=UTC)
OBJECTS = Path(__file__).resolve().parents[4] / "contracts/api/objects.json"


def _next(record: Attention, task_state: str = "idle", **facts: Any) -> str | None:
    return hub_next(Inputs(task_state, None, main_id=MAIN, **facts), record)


@pytest.mark.parametrize(
    ("record", "task_state", "facts", "expected"),
    [
        (Attention("working", "working"), "working", {"turn_runs": True, "pull_open": True}, "works"),
        (Attention("working", "subagents"), "working", {"turn_runs": True}, "works"),
        (Attention("working", "operation"), "working", {"machine_runs": True}, "works"),
        # a task that only waits for a test machine or for a subagent's start: no work
        (Attention("working", "operation"), "working", {}, "continues"),
        (Attention("working", "subagents"), "working", {}, "continues"),
        # its device is silent: nobody knows whether it goes on
        (Attention("working", "working"), "working", {"silent_since": AT}, "unknown"),
        (Attention("working", "operation"), "working", {"silent_since": AT}, "unknown"),
        (Attention("working", "queued"), "scheduling", {}, "continues"),
        # a subagent works while the main session waits for a place: the task is still said to start
        (Attention("working", "queued"), "scheduling", {"turn_runs": True}, "continues"),
        (Attention("working", "starting"), "starting", {}, "continues"),
        (Attention("working", "starting"), "starting", {"silent_since": AT}, "unknown"),
        # it waits for GitHub's quota or for a continuation until a known time
        (Attention("blocked", "github_wait", wait_until=AT), "working", {}, "continues"),
        (Attention("blocked", "model_retry", wait_until=AT), "idle", {"pull_open": True}, "continues"),
        (Attention("blocked", "model_retry", wait_until=AT), "idle", {"silent_since": AT}, "unknown"),
        (Attention("working", "github_wait", wait_until=AT), "working", {"turn_runs": True}, "works"),
        (Attention("blocked", "quota_wait"), "idle", {}, "continues"),
        (Attention("blocked", "urgency_hold"), "idle", {}, "continues"),
        # the scheduler takes the task to another device by itself
        (Attention("blocked", "device_failed"), "scheduling", {}, "continues"),
        (Attention("blocked", "device_unreachable"), "scheduling", {}, "continues"),
        # a person decides first, whatever else is known
        (Attention("needs_decision", "device_missing"), "scheduling", {}, "person"),
        (Attention("needs_decision", "merge"), "idle", {"pull_open": True}, "person"),
        (Attention("needs_decision", "question"), "working", {"turn_runs": True}, "person"),
        # the owner may choose DFX access, and without a choice the task goes on when the quota is back
        (Attention("needs_decision", "quota_choice", wait_until=AT), "idle", {"pull_open": True}, "continues"),
        # a stuck task needs somebody; its open pull request does not hide that
        (Attention("blocked", "session_failed"), "failed", {}, "person"),
        (Attention("blocked", "session_failed"), "failed", {"pull_open": True}, "person"),
        (Attention("blocked", "model_refused"), "idle", {"pull_open": True}, "person"),
        (Attention("done", "pull_checks_red"), "idle", {"pull_open": True}, "watches_pull"),
        (Attention("done", "pull_hub_merge"), "idle", {"pull_open": True}, "merges"),
        (Attention("done", "pull_person"), "idle", {"pull_open": True}, "person"),
        (Attention("done", "idle"), "idle", {}, "nothing"),
        # the hub still hands a prompt on, or is about to book the task as finished
        (Attention("done", "idle"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("done", "pull_checks_red"), "idle", {"prompt_waits": True, "pull_open": True}, "continues"),
        (Attention("done", "idle"), "idle", {"prompt_waits": True, "silent_since": AT}, "unknown"),
        (Attention("done", "idle"), "idle", {"closes": True}, "continues"),
        (Attention("done", "unstarted"), "idle", {}, "nothing"),
        (Attention("done", "closed"), "closed", {}, None),
    ],
)
def test_the_next_step_of_the_hub(
    record: Attention, task_state: str, facts: dict[str, Any], expected: str | None
) -> None:
    assert _next(record, task_state, **facts) == expected


@pytest.mark.parametrize(("field", "reason"), [("github_wait_until", "github_wait"), ("retry_until", "model_retry")])
def test_a_wait_beside_something_that_works_is_work_and_alone_a_wait(field: str, reason: str) -> None:
    """KONZEPT E-106: category, state word, overview, situation, task state and next step tell the same."""
    working = ("working", "working", "working", "working", "working", "works")
    waiting = ("blocked", "paused", "no_agent", "paused", "noagent", "continues")
    for task_state, facts, expected in (
        ("working", {"turn_runs": True}, working),
        ("working", {"machine_runs": True}, working),
        ("working", {}, waiting),
        ("idle", {}, waiting),
    ):
        inputs = Inputs(task_state, None, main_id=MAIN, main_state="idle", **{field: AT}, **facts)  # type: ignore[arg-type]
        record = derive(inputs)
        assert (record.reason, record.wait_until, record.ref_kind) == (reason, AT, None)
        shown = served(record.category, record.reason, owner=MAIN, ref_id=None)
        assert (
            record.category,
            shown["agent_state"],
            shown["overview"],
            shown["situation"],
            shown["work_state"],
            hub_next(inputs, record),
        ) == expected
        assert ((record.category, record.reason) in OWN_WAITS) is (expected is waiting)


def test_no_record_says_that_it_works_and_that_it_waits() -> None:
    """Every record of every category, with and without something that works: `works` stands only under the overview
    `working`, a paused or resting record never has it, and a record that waits for a person says so."""
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in reasons:
            shown = served(category, reason, owner=MAIN, ref_id=None)
            for runs in (False, True):
                step = _next(Attention(category, reason), "idle", turn_runs=runs)
                if step == "works":
                    assert runs, (category, reason)
                    assert (shown["overview"], shown["work_state"]) == ("working", "working"), (category, reason)
                if shown["agent_state"] == "paused":
                    assert step == "continues", (category, reason)
                if shown["overview"] == "waiting" and reason != "quota_choice":
                    assert step == "person", (category, reason)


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
                    assert found != "unknown", (category, reason)  # no device is silent


def test_the_reasons_that_name_no_cause_are_reasons_of_a_resting_task() -> None:
    assert set(CATEGORIES["done"][1]) > UNNAMED_REASONS
