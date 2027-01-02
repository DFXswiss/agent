"""U-HUB-attention (what the clients show of a record, contracts/changes/ATTENTION-STATE.md): the hub derives the state
word, the kind of its "since" line, the overview, the situation, the next step and the person a record waits for on
every read - in the attention list, the task read, the main agents, the task list rows and the `attention` frame - and
the clients compute none of it. The shared fixture `contracts/fixtures/api/orgs-attention.response/valid/agent-states.
json` names every state word with written-out values: this suite proves the hub produces exactly them, the web client's
suite (`web/tests/ui/agent-states.test.tsx`) renders them and the tool's (`tests/platform/tool/test_attention.py`)
prints them."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import store
from agent_hub.attention.derive import (
    AGENT_STATES,
    CATEGORIES,
    OVERVIEW,
    SINCE_KINDS,
    SITUATIONS,
    WORK_STATES,
    agent_state,
    next_action,
    waiting_action,
    waits_for,
)
from agent_hub.crypto.encoding import parse_time
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from agent_platform import diagnose
from agent_platform import tasks as tool_tasks
from tests.platform.hub.attention.support import Situation, attention_frames

SHARED = Path(__file__).resolve().parents[4] / "contracts/fixtures/api/orgs-attention.response/valid/agent-states.json"
OWNER = UUID("0190f000-0000-7000-8000-0000000000a1")
PERSON = UUID("0190f000-0000-7000-8000-0000000000a2")
TIMES = ("since", "updated_at", "wait_until", "stands_since")
IDS = ("task_id", "ref_id")


def _raw(attention: dict[str, Any], owner: str) -> tuple[Any, ...]:
    """The stored columns of a fixture's record in the order of `store.ROW_COLUMNS`."""

    def column(name: str) -> Any:
        value = attention.get(name)
        if value is None:
            return None
        if name in TIMES:
            return parse_time(value)
        return UUID(value) if name in IDS else value

    need = "pulls_unfinished" if "pulls_unfinished" in attention else None
    return (*(column(name) for name in store.ROW_FIELDS), UUID(owner), need)


def test_the_hub_produces_every_value_of_the_shared_fixture() -> None:
    items = json.loads(SHARED.read_text())["items"]
    assert {item["attention"]["agent_state"] for item in items} == set(SINCE_KINDS)
    for item in items:
        task, attention = item["task"], item["attention"]
        assert store.attention_json(_raw(attention, task["owner_id"])) == attention, task["task_id"]
        assert waiting_action(task["state"], task["state_reason"]) == task.get("waiting_action")


BY_RECORD = {
    "needs_decision/question": "question",
    "needs_decision/approval": "question",
    "needs_decision/connection_missing": "question",
    "needs_decision/credit_empty": "question",
    "needs_decision/device_missing": "question",
    "needs_decision/quota_choice": "question",
    "needs_decision/assigned": "assigned",
    "needs_decision/merge": "merge",
    "blocked/session_failed": "failed",
    "blocked/guest_error": "failed",
    "blocked/device_unreachable": "failed",
    "blocked/model_access_missing": "failed",
    "blocked/no_capacity": "failed",
    "blocked/operation_refused": "failed",
    "blocked/device_failed": "failed",
    "blocked/limit_reached": "failed",
    "blocked/vm_set_aside": "failed",
    "blocked/quota_wait": "paused",
    "blocked/skills_unavailable": "failed",
    "blocked/conflict_untold": "failed",  # ADR-608 amendment of 2026-12-12: nobody was told of a conflict
    "blocked/urgency_hold": "paused",  # ADR-1148 section 7: it continues by itself, like a quota wait
    "blocked/pulls_unfinished": "failed",  # ADR-1490: the agent stopped with review work open, a person looks
    "blocked/model_retry": "paused",  # ADR-4686: it stands still until the platform continues its turn
    "needs_decision/model_refused": "question",  # ADR-4686: nothing continues it by itself, a person has the next step
    "blocked/ended_early": "failed",  # ADR-4681: the last turn stopped early and nothing continued it
    # ADR-4681: the hub cannot prove the end of the work, or that a close loses nothing: no result and no failure
    "blocked/end_unchecked": "unknown",
    "blocked/result_unread": "unknown",
    "blocked/pull_missing": "unknown",
    "blocked/terminal_open": "unknown",
    "blocked/files_unsaved": "unknown",
    "blocked/files_unknown": "unknown",
    "blocked/pulls_unheard": "unknown",  # ADR-1517 section 10: a silent device, so nobody knows that the agent failed
    "blocked/wake_undelivered": "failed",  # ADR-4685: a step ended, but the hub could not wake the agent for it
    "blocked/wake_pending": "paused",  # KONZEPT E-106: a step ended, the agent is being woken - no work and no end
    "blocked/wake_unknown": "paused",  # the same while its device is away: never working
    "needs_decision/confirmation": "question",  # ADR-4759: a send waits until a person confirms it
    "working/working": "working",
    "working/operation": "working",
    "working/subagents": "working",
    # what the task waits for by itself, and a device that does not answer (ADR-4759)
    "pending/queued": "starting",
    "pending/starting": "starting",
    "pending/operation": "waits",
    "pending/test_vm": "waits",
    "pending/work_vm": "waits",
    "pending/github_wait": "waits",
    "pending/checks": "waits",
    "pending/mail": "waits",
    "pending/host": "waits",
    "pending/subagent": "waits",
    "pending/quota_wait": "paused",
    "pending/urgency_hold": "paused",
    "pending/device": "waits",
    "pending/repair_place": "waits",  # ADR-5456: a repair task the hub starts once one of the few places is free
    "unknown/device_silent": "unknown",
    "unknown/test_unreported": "unknown",
    "done/idle": "result",
    "done/closed": "closed",
    "done/unstarted": "none",
    # what an open pull request of the resting task lacks (contracts/changes/PULL-LACKS.md)
    "done/pull_late_silent": "pull",
    "done/pull_late_change_unread": "pull",
    "done/pull_late_merge_unknown": "pull",
    "done/pull_late_carry_pending": "pull",
    "done/pull_late_light_missing": "pull",
    "done/pull_late_review2_unread": "pull",
    "done/pull_many_rounds": "pull",
    "done/pull_job_again": "pull",
    "done/pull_draft": "pull",
    "done/pull_conflict": "pull",
    "done/pull_checks_red": "pull",
    "done/pull_review_defects": "pull",
    "done/pull_review_missing": "pull",
    "done/pull_checks_missing": "pull",
    "done/pull_checks_running": "pull",
    "done/pull_person": "pull",
    "done/pull_held": "pull",
    "done/pull_undecided": "pull",
    "done/pull_unread": "pull",
    "done/pull_hub_merge": "pull",
}
"""The state word of every record of `contracts/enums/attention.json` (the web client's table before the move)."""


def test_every_record_has_one_state_word_with_its_since_line() -> None:
    every = [f"{category}/{reason}" for category, (_order, reasons) in CATEGORIES.items() for reason in reasons]
    assert sorted(every) == sorted(BY_RECORD)
    for key, expected in BY_RECORD.items():
        category, reason = key.split("/")
        assert agent_state(category, reason) == expected, key
        assert expected in SINCE_KINDS
    assert set(AGENT_STATES) == set(CATEGORIES)
    # a record stored before ADR-081's move of the quota wait (2026-12-01) is paused as well
    assert agent_state("working", "quota_wait") == "paused"
    # a reason a later release adds takes its category's word; a category this release does not know is none
    assert agent_state("needs_decision", "later") == "question"
    assert agent_state("blocked", "later") == "failed"
    assert agent_state("later", "x") == "none"


@pytest.mark.parametrize(
    ("category", "reason", "expected"),
    [
        ("needs_decision", "question", "answer"),
        ("needs_decision", "approval", "approve"),
        ("needs_decision", "connection_missing", "connect"),
        ("needs_decision", "device_missing", "assign"),
        ("needs_decision", "credit_empty", "continue"),
        ("needs_decision", "quota_choice", "consent"),
        ("needs_decision", "assigned", None),
        ("needs_decision", "later", None),
        ("blocked", "model_access_missing", "model"),
        ("blocked", "session_failed", "retry"),
        ("blocked", "guest_error", "retry"),
        ("blocked", "device_unreachable", "retry"),
        ("blocked", "no_capacity", "retry"),
        ("blocked", "vm_set_aside", "retry"),
        ("blocked", "operation_refused", None),
        # the admins must fix the organization's skill source first; a retry alone fails the same way (ADR-433)
        ("blocked", "skills_unavailable", None),
        # "Open task": the pull request's link names why (ADR-608 amendment of 2026-12-12)
        ("blocked", "conflict_untold", None),
        # "Open task" and write to the agent: the platform's one wake did not finish the reviews (ADR-1490)
        ("blocked", "pulls_unfinished", None),
        # nothing helps before the device answers again (ADR-1517 section 10)
        ("blocked", "pulls_unheard", None),
        # it continues by itself: nothing to do
        ("blocked", "quota_wait", None),
        # it continues by itself, and a raised urgency lifts the hold at once (ADR-1148 section 7 point 5)
        ("blocked", "urgency_hold", "urgency"),
        # it moves by itself, also with a device chosen by hand (rule E-78 point 6, ADR-087 section 3)
        ("blocked", "device_failed", None),
        ("working", "working", None),
        ("pending", "queued", None),
        ("unknown", "device_silent", None),
        ("needs_decision", "model_refused", None),
        ("needs_decision", "confirmation", None),
        ("done", "idle", None),
        ("done", "pull_review_missing", None),
    ],
)
def test_the_next_step_of_a_record(category: str, reason: str, expected: str | None) -> None:
    assert next_action(category, reason) == expected


@pytest.mark.parametrize(
    ("state", "reason", "expected"),
    [
        ("scheduling", "no_device", "assign"),
        # no longer given (rule E-78), kept for tasks stored with them
        ("scheduling", "placement_full", "automatic"),
        ("scheduling", "placement_offline", "automatic"),
        ("scheduling", "device_failed", None),
        ("scheduling", "capacity_exhausted", None),
        ("scheduling", None, None),
        ("working", "no_device", None),
    ],
)
def test_the_step_of_a_task_that_waits_for_a_place(state: str, reason: str | None, expected: str) -> None:
    assert waiting_action(state, reason) == expected


def test_a_record_waits_for_the_owner_or_the_person_it_names() -> None:
    assert waits_for(OWNER, "question", None) == OWNER
    assert waits_for(OWNER, "confirmation", PERSON) == PERSON
    assert waits_for(OWNER, "assigned", PERSON) == PERSON
    assert waits_for(OWNER, "assigned", None) is None


def _tasks(situation: Situation, **params: str) -> list[dict[str, Any]]:
    response = situation.scene.writer.browser.get(f"/v1/workgroups/{situation.desk.wg}/tasks", params=params)
    assert response.status_code == 200, response.text
    return list(response.json()["tasks"])


def test_every_row_of_a_task_list_carries_its_record(situation: Situation) -> None:
    """The task list rows carry the hub's record, in every order of the list (the web client's rows never guess the
    state from the list's filter); a task without a record yet carries null, a task waiting for a device its step."""
    scene, wg = situation.scene, situation.desk.wg
    asked = situation.insert_task(wg, scene.writer.id, state="idle")
    situation.insert_record(asked, wg, scene.writer.id, ("needs_decision", "question"), situation.hub.clock())
    bare = situation.insert_task(wg, scene.writer.id, state="scheduling")
    situation.desk.execute("UPDATE hub.task SET state_reason = 'no_device' WHERE id = %s", bare)
    for order in ("activity", "urgency", "tokens"):
        rows = {row["task_id"]: row for row in _tasks(situation, order=order)}
        assert rows[asked]["attention"]["agent_state"] == "question"
        assert rows[asked]["attention"]["next_action"] == "answer"
        assert rows[asked]["attention"]["waits_for"] == scene.writer.id
        assert "waiting_action" not in rows[asked]
        assert rows[bare]["attention"] is None
        assert rows[bare]["waiting_action"] == "assign"
    listed = situation.scene.writer.browser.get(
        f"/v1/orgs/{situation.desk.org}/attention", params={"category": "needs_decision"}
    )
    assert listed.json()["items"][0]["attention"]["situation"] == "answer"
    task = situation.scene.writer.browser.get(f"/v1/tasks/{asked}").json()
    assert task["attention"]["overview"] == "waiting"


def _told(situation: Situation, task: str) -> dict[str, Any]:
    """What every surface says of the only task of the org: its page and `task show`, the lists it stands in, the
    counters it counts in and the finding of `diagnose --task`."""
    browser, org = situation.scene.writer.browser, situation.desk.org

    def get(path: str, **params: str) -> dict[str, Any]:
        response = browser.get(path, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    answer = get(f"/v1/tasks/{task}")
    row, record = answer["task"], answer["attention"]
    [listed] = _tasks(situation)
    assert listed["attention"] == record
    counts, summary = get(f"/v1/orgs/{org}/tasks/counts"), get(f"/v1/orgs/{org}/attention/summary")
    overviews = [name for name in OVERVIEW if get(f"/v1/orgs/{org}/attention", overview=name)["items"]]
    situations = [name for name in SITUATIONS if get(f"/v1/orgs/{org}/attention", situation=name)["items"]]
    opened = {"open_total", *(f"open_{name}" for name in (*overviews, *situations))}
    assert {name for name, number in summary.items() if number and name.startswith("open_")} == opened
    states = [name for name in WORK_STATES if _tasks(situation, work_state=name)]
    for group, names in (("by_work_state", states), ("by_overview", overviews), ("by_situation", situations)):
        assert [name for name, number in counts[group].items() if number] == names, group
    account: Any = SimpleNamespace(call=lambda _method, path: get(path))
    return {
        "page": (record["work_state"], record["overview"], record["situation"]),
        "lists": (*states, *overviews, *situations),
        "state": tool_tasks.record_field(row, record, "agent_state"),
        "next": tool_tasks.standstill(row, record)["hub_next"],
        "finding": diagnose._open(account, task, answer, row)["reason"],
    }


WAITS = ("noagent", "no_agent", "paused")
WORKS = ("working", "working", "working")
PENDING = ("pending", "pending", "pending")


@pytest.mark.parametrize(
    ("column", "shown", "state", "finding"),
    [
        ("github_wait_until", PENDING, "waits", "task_pending"),
        ("retry_wait_until", WAITS, "paused", "task_continues"),
    ],
)
def test_every_surface_tells_the_same_of_a_wait_and_of_the_work_beside_it(
    situation: Situation, column: str, shown: tuple[str, ...], state: str, finding: str
) -> None:
    """KONZEPT E-106: one stored derivation, so the page, the lists, the counters, the tool and diagnose agree."""
    task, session = situation.working()
    until = situation.hub.clock() + timedelta(hours=1)
    situation.desk.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", until, session)
    situation.refresh(task)
    works = {"page": WORKS, "lists": WORKS, "state": "working", "next": "works", "finding": "task_running"}
    assert _told(situation, task) == works
    situation.step(session, "idle")
    waits = {"page": shown, "lists": shown, "state": state, "next": "continues", "finding": finding}
    assert _told(situation, task) == waits


@pytest.mark.parametrize(
    ("reason", "step", "finding"),
    [
        ("quota_wait", "continues", "task_continues"),
        ("urgency_hold", "continues", "task_continues"),
        ("wake_pending", "continues", "task_waking"),
        ("wake_unknown", "unknown", "task_wake_unknown"),
    ],
)
def test_every_surface_tells_the_same_of_the_other_waits(
    situation: Situation, reason: str, step: str, finding: str
) -> None:
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task = situation.insert_task(wg, owner, state="idle")
    situation.insert_record(task, wg, owner, ("blocked", reason), situation.hub.clock())
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = %s WHERE task_id = %s", step, task)
    waits = {"page": WAITS, "lists": WAITS, "state": "paused", "next": step, "finding": finding}
    assert _told(situation, task) == waits


def test_every_surface_says_unknown_of_a_silent_device(situation: Situation) -> None:
    """ADR-1517 section 10: nobody knows whether the agent works, so nothing says that it does, waits or failed."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task = situation.insert_task(wg, owner, state="idle")
    situation.insert_record(task, wg, owner, ("blocked", "pulls_unheard"), situation.hub.clock())
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = 'unknown' WHERE task_id = %s", task)
    stuck = ("noagent", "no_agent", "stuck")
    silent = {"page": stuck, "lists": stuck, "state": "unknown", "next": "unknown", "finding": "pulls_unheard"}
    assert _told(situation, task) == silent


def test_a_choice_of_device_sends_the_record_again(situation: Situation, published: MemoryPublisher) -> None:
    """The next step of `blocked/device_failed` depends on the task's choice: a change of it sends the record again
    with a later `updated_at`; a task without a record sends nothing."""
    scene, wg = situation.scene, situation.desk.wg
    task = situation.insert_task(wg, scene.writer.id, state="idle")
    recorded = situation.hub.clock()
    situation.insert_record(task, wg, scene.writer.id, ("blocked", "device_failed"), recorded)
    browser = scene.writer.browser
    # a device only a platform operator chooses (rule E-78); a choice stored before it, released by the writer
    situation.desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", scene.device.id, task)
    refused = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": scene.device.id, "vm_id": None})
    assert refused.status_code == 403
    situation.hub.clock.advance(1)
    released = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
    assert released.status_code == 200, released.text
    free = attention_frames(published)[-1][1]
    assert (free["task_id"], free["next_action"]) == (task, None)
    assert parse_time(free["updated_at"]) > recorded
    sent = len(attention_frames(published))
    effects = Effects()
    with situation.hub.pool.connection() as connection, connection.transaction():
        store.announce(connection, situation.insert_task(wg, scene.writer.id), situation.hub.clock(), effects)
    assert effects.frames == []
    assert len(attention_frames(published)) == sent
