"""U-HUB-attention (the overview of the open tasks, ADR-108): every attention record falls into exactly one of the
groups of the start page and the task dashboard, except a closed task."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest

from agent_hub.attention.derive import (
    CATEGORIES,
    OVERVIEW,
    PULL_LACKS,
    SITUATION_OVERVIEW,
    SITUATIONS,
    Attention,
    Inputs,
    derive,
    overview_of,
    situation_of,
    situation_reasons,
)


@pytest.mark.parametrize(
    ("category", "reason", "expected"),
    [
        ("working", "working", "working"),
        ("blocked", "quota_wait", "no_agent"),
        ("blocked", "urgency_hold", "no_agent"),  # ADR-1148 section 7
        ("pending", "queued", "pending"),
        ("needs_decision", "question", "waiting"),
        ("needs_decision", "device_missing", "waiting"),
        ("blocked", "session_failed", "no_agent"),
        # a captured task that was never started, and a task that lies idle
        ("done", "idle", "no_agent"),
        ("done", "closed", None),
        ("unknown", "device_silent", "unknown"),
        ("later", "x", None),
    ],
)
def test_one_overview_per_record(category: str, reason: str, expected: str | None) -> None:
    assert overview_of(category, reason) == expected


def test_every_category_is_in_one_overview() -> None:
    named = [category for categories in OVERVIEW.values() for category in categories]
    assert sorted(named) == sorted(CATEGORIES)


@pytest.mark.parametrize(
    ("category", "reason", "expected"),
    [
        ("needs_decision", "question", "answer"),
        ("needs_decision", "approval", "answer"),
        ("needs_decision", "assigned", "person"),
        ("needs_decision", "merge", "merge"),
        ("needs_decision", "credit_empty", "decision"),
        ("needs_decision", "confirmation", "decision"),
        # a reason a later release adds stays in its category's situation for every other reason
        ("needs_decision", "later_reason", "decision"),
        # waiting for model quota continues by itself: "Paused", not "Stuck" (the card's word, #376)
        ("blocked", "quota_wait", "paused"),
        # held by the urgency rule, it continues by itself as well (ADR-1148 section 7)
        ("blocked", "urgency_hold", "paused"),
        ("blocked", "session_failed", "stuck"),
        ("done", "idle", "result"),
        ("done", "unstarted", "todo"),
        ("done", "later_reason", "result"),
        ("done", "closed", None),
        ("pending", "queued", "pending"),
        ("unknown", "device_silent", "unknown"),
        ("later", "x", None),
    ],
)
def test_one_situation_per_record(category: str, reason: str, expected: str | None) -> None:
    """HOT-53: the start page's tiles - one situation per record of an open task, none for a closed one."""
    assert situation_of(category, reason) == expected


def test_every_situation_lies_in_one_overview_and_covers_every_reason_once() -> None:
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in reasons:
            situation = situation_of(category, reason)
            overview = overview_of(category, reason)
            assert (situation is None) == (overview is None), (category, reason)
            if situation is not None:
                assert SITUATION_OVERVIEW[situation] == overview, (category, reason)
                found, listed, negated = situation_reasons(situation)
                assert found == category, (category, reason)
                assert (reason in listed) != negated, (category, reason)
    assert set(SITUATION_OVERVIEW) == set(SITUATIONS)


def test_an_idle_task_waits_for_the_merge_only_when_nothing_else_is_missing() -> None:
    idle = Inputs(task_state="idle", task_reason=None, main_id=UUID("0190f000-0000-7000-8000-0000000000b2"))
    assert derive(idle) == Attention("done", "idle")
    assert derive(replace(idle, pull="merge")) == Attention("needs_decision", "merge")
    # every other lack is named, waits for nobody and stands in its own situation
    for lack in PULL_LACKS:
        assert derive(replace(idle, pull=lack)) == Attention("done", lack)
        assert (situation_of("done", lack), overview_of("done", lack)) == ("pull", "no_agent")
    # an assignment to a person who has not begun comes first
    person = UUID("0190f000-0000-7000-8000-0000000000a1")
    assert derive(replace(idle, main_id=None, pull="merge", assigned_to=person)) == Attention(
        "needs_decision", "assigned", "user", person
    )


def test_a_task_nobody_started_is_not_a_result() -> None:
    """HOT-53 (review of #404): a captured task without a main session is `done/unstarted`, situation `todo`."""
    unstarted = Inputs(task_state="idle", task_reason=None, main_id=None)
    assert derive(unstarted) == Attention("done", "unstarted")
    assert situation_of("done", "unstarted") == "todo"
    started = replace(unstarted, main_id=UUID("0190f000-0000-7000-8000-0000000000b1"))
    assert derive(started) == Attention("done", "idle")
