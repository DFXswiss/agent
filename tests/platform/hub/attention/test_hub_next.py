"""What the hub does next with a task (ADR-4783), as a pure function of the facts, the category and the state word:
every record of every category has one, also a reason a later release adds, and it never contradicts what the
clients show; and the beginnings the record stores beside it (`agent_hub.attention.store`), without a database."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import store
from agent_hub.attention.derive import (
    CATEGORIES,
    HUB_NEXT,
    NEXT_STEPS,
    QUIET_WAITS,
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
        (Attention("working", "working"), "working", {"pull_open": True}, "works"),
        (Attention("working", "subagents"), "working", {}, "works"),
        (Attention("working", "operation"), "working", {}, "works"),
        # a part of it works while another one depends on a silent device
        (Attention("working", "working"), "working", {"silent_since": AT}, "works"),
        # a task that only waits for a test machine, a subagent or something else: no work (ADR-4759)
        (Attention("pending", "test_vm"), "pending", {}, "continues"),
        (Attention("pending", "subagent"), "pending", {"pull_open": True}, "continues"),
        (Attention("pending", "subagent"), "pending", {"silent_since": AT}, "unknown"),
        (Attention("pending", "github_wait", wait_until=AT), "pending", {}, "continues"),
        # its device is silent, or its runner does not say whether a test runs: nobody knows whether it goes on
        (Attention("unknown", "device_silent"), "unknown", {"silent_since": AT}, "unknown"),
        (Attention("unknown", "test_unreported"), "unknown", {}, "unknown"),
        (Attention("pending", "queued"), "scheduling", {}, "continues"),
        (Attention("pending", "starting"), "starting", {}, "continues"),
        (Attention("pending", "starting"), "starting", {"silent_since": AT}, "unknown"),
        # the platform continues a refused turn at a known time
        (Attention("blocked", "model_retry", wait_until=AT), "idle", {"pull_open": True}, "continues"),
        (Attention("blocked", "model_retry", wait_until=AT), "idle", {"silent_since": AT}, "unknown"),
        (Attention("blocked", "quota_wait"), "idle", {}, "continues"),
        (Attention("blocked", "urgency_hold"), "idle", {}, "continues"),
        # the hub wakes the agent for the end of a step (ADR-4685), knows nothing while its device is away, or gave up
        (Attention("blocked", "wake_pending"), "idle", {"wake_since": AT, "pull_open": True}, "continues"),
        (Attention("blocked", "wake_unknown"), "idle", {"wake_since": AT, "silent_since": AT}, "unknown"),
        (Attention("blocked", "wake_undelivered"), "idle", {"pull_open": True}, "person"),
        # the hub cannot prove the end (ADR-4681): somebody looks at it, but the wake for a result may still come
        (Attention("blocked", "end_unchecked"), "idle", {}, "person"),
        (Attention("blocked", "files_unsaved"), "idle", {}, "person"),
        (Attention("blocked", "ended_early"), "idle", {}, "person"),
        (Attention("blocked", "result_unread"), "idle", {}, "continues"),
        (Attention("blocked", "result_unread"), "idle", {"silent_since": AT}, "unknown"),
        # the scheduler takes the task to another device by itself
        (Attention("blocked", "device_failed"), "scheduling", {}, "continues"),
        (Attention("blocked", "device_unreachable"), "scheduling", {}, "continues"),
        # a person decides first, whatever else is known
        (Attention("needs_decision", "device_missing"), "scheduling", {}, "person"),
        (Attention("needs_decision", "merge"), "idle", {"pull_open": True}, "person"),
        (Attention("needs_decision", "question"), "working", {}, "person"),
        # the owner may choose DFX access, and without a choice the task goes on when the quota is back
        (Attention("needs_decision", "quota_choice", wait_until=AT), "idle", {"pull_open": True}, "continues"),
        # a stuck task needs somebody; its open pull request does not hide that
        (Attention("blocked", "session_failed"), "failed", {}, "person"),
        (Attention("blocked", "session_failed"), "failed", {"pull_open": True}, "person"),
        (Attention("needs_decision", "model_refused"), "idle", {"pull_open": True}, "person"),
        (Attention("done", "pull_checks_red"), "idle", {"pull_open": True}, "watches_pull"),
        (Attention("done", "pull_hub_merge"), "idle", {"pull_open": True}, "merges"),
        (Attention("done", "pull_person"), "idle", {"pull_open": True}, "person"),
        (Attention("done", "idle"), "idle", {}, "nothing"),
        # the hub still hands a prompt on, or is about to book the task as finished
        (Attention("pending", "device"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("done", "pull_checks_red"), "idle", {"prompt_waits": True, "pull_open": True}, "continues"),
        (Attention("pending", "device"), "idle", {"prompt_waits": True, "silent_since": AT}, "unknown"),
        # also to a stuck task, and to one whose end is not proven
        (Attention("blocked", "ended_early"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("blocked", "end_unchecked"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("blocked", "files_unsaved"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("blocked", "ended_early"), "idle", {"prompt_waits": True, "silent_since": AT}, "unknown"),
        (Attention("done", "idle"), "idle", {"closes": True}, "continues"),
        # an operation of a resting task runs on a silent device; who has the pull request is known all the same
        (Attention("done", "idle"), "idle", {"silent_since": AT}, "unknown"),
        (Attention("done", "pull_checks_red"), "idle", {"silent_since": AT, "pull_open": True}, "unknown"),
        (Attention("done", "pull_hub_merge"), "idle", {"silent_since": AT, "pull_open": True}, "merges"),
        (Attention("done", "pull_person"), "idle", {"silent_since": AT, "pull_open": True}, "person"),
        (Attention("done", "unstarted"), "idle", {}, "nothing"),
        (Attention("pending", "repair_place"), "idle", {}, "continues"),
        (Attention("done", "closed"), "closed", {}, None),
    ],
)
def test_the_next_step_of_the_hub(
    record: Attention, task_state: str, facts: dict[str, Any], expected: str | None
) -> None:
    assert _next(record, task_state, **facts) == expected


WORKS = ("working", "working", "working", "working", "working", "works")


@pytest.mark.parametrize(
    ("inputs", "reason", "expected"),
    [
        (Inputs("working", None, MAIN, "working", main_working=True, retry_until=AT), "working", WORKS),
        (
            Inputs("idle", None, MAIN, "idle", retry_until=AT),
            "model_retry",
            ("blocked", "paused", "no_agent", "paused", "noagent", "continues"),
        ),
        (Inputs("working", None, MAIN, "working", main_working=True, wait_until=AT), "working", WORKS),
        (
            Inputs("pending", "github_wait", MAIN, "idle", wait_until=AT),
            "github_wait",
            ("pending", "waits", "pending", "pending", "pending", "continues"),
        ),
    ],
)
def test_a_wait_beside_something_that_works_is_work_and_alone_a_wait(
    inputs: Inputs, reason: str, expected: tuple[str, ...]
) -> None:
    """KONZEPT E-106: category, state word, overview, situation, task state and next step tell the same."""
    record = derive(inputs)
    assert (record.reason, record.wait_until) == (reason, None if expected is WORKS else AT)
    assert record.ref_kind is None
    shown = served(record.category, record.reason, owner=MAIN, ref_id=None)
    assert (
        record.category,
        shown["agent_state"],
        shown["overview"],
        shown["situation"],
        shown["work_state"],
        hub_next(inputs, record),
    ) == expected
    assert ((record.category, record.reason) in QUIET_WAITS) is (reason == "model_retry")


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"prompt_waits": True}, ("pending", "device", "waits", "pending", "continues")),
        # the prompt's turn may still finish what the last one left open, so its end is not judged yet
        ({"prompt_waits": True, "ended_early": True}, ("pending", "device", "waits", "pending", "continues")),
        ({"prompt_waits": True, "end_unchecked": True}, ("pending", "device", "waits", "pending", "continues")),
        ({"prompt_waits": True, "unsaved": "pull_missing"}, ("pending", "device", "waits", "pending", "continues")),
        # what names more than the prompt stays first
        ({"prompt_waits": True, "wake_since": AT}, ("blocked", "wake_pending", "paused", "paused", "continues")),
        ({"prompt_waits": True, "pull": "pull_draft"}, ("done", "pull_draft", "pull", "pull", "continues")),
        # without a prompt the turn left a result, also while the hub is about to book it
        ({"closes": True}, ("done", "idle", "result", "result", "continues")),
        ({}, ("done", "idle", "result", "result", "nothing")),
    ],
)
def test_a_prompt_no_turn_took_is_a_wait_and_no_result(facts: dict[str, Any], expected: tuple[str, ...]) -> None:
    """KONZEPT E-106: a resting task whose computer still has to hand a prompt on never reads "Result ready"."""
    inputs = Inputs("idle", None, MAIN, "idle", **facts)
    record = derive(inputs)
    shown = served(record.category, record.reason, owner=MAIN, ref_id=None)
    found = (record.category, record.reason, shown["agent_state"], shown["situation"], hub_next(inputs, record))
    assert found == expected


def test_no_record_says_that_it_works_and_that_it_waits() -> None:
    """Every record of every category: `works` stands exactly under the overview `working`, a paused record goes on by
    itself, and a record that waits for a person says so."""
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in reasons:
            shown = served(category, reason, owner=MAIN, ref_id=None)
            step = _next(Attention(category, reason), "idle")
            assert (step == "works") is (shown["overview"] == "working"), (category, reason)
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
                    # no device is silent but the one the record itself names (ADR-1517 section 10, ADR-4759)
                    unknown = category == "unknown" or reason == "pulls_unheard"
                    assert (found == "unknown") is unknown, (category, reason)


def test_the_reasons_that_name_no_cause_say_only_that_a_task_rests() -> None:
    """Every wait names its cause, and a task that works stands nowhere."""
    assert set(CATEGORIES["done"][1]) > UNNAMED_REASONS
    for category in ("working", "pending", "unknown", "blocked", "needs_decision"):
        assert not UNNAMED_REASONS & set(CATEGORIES[category][1])


STARTED = AT - timedelta(hours=2)
STORED = store.Stored(
    MAIN, MAIN, MAIN, "working", "working", None, None, STARTED, 3, 0, 0, hub_next="works", stands_since=None
)
"""A record two hours old whose task works."""


def _store(current: store.Stored, record: Attention, *, state_at: datetime = AT, **facts: Any) -> store.Stored:
    """The record the hub stores at `AT` in place of `current`."""
    captured, waits_since = facts.pop("captured_at", None), facts.pop("waits_since", None)
    prompt_at = facts.pop("prompt_at", None)
    inputs = Inputs(facts.pop("task_state", "idle"), facts.pop("task_reason", None), main_id=MAIN, **facts)
    read = store.Read(inputs, 0, 0, state_at, captured, waits_since, prompt_at=prompt_at)
    return store._next(current, False, record, read, AT)


def test_a_standstill_after_work_begins_now_whatever_older_time_the_record_names() -> None:
    """The stop of a turn that a test outlasted, and a step captured long ago that is opened again after it was closed:
    `since` is that older time, the standstill is not."""
    stopped = AT - timedelta(minutes=30)
    outlasted = _store(STORED, Attention("needs_decision", "model_refused"), state_at=stopped)
    assert (outlasted.since, outlasted.stands_since, outlasted.cause_since) == (stopped, AT, AT)
    closed = replace(STORED, category="done", reason="closed", hub_next=None)
    captured = AT - timedelta(days=3)
    opened = _store(closed, Attention("needs_decision", "assigned"), captured_at=captured)
    assert (opened.since, opened.stands_since, opened.cause_since) == (captured, AT, AT)
    # an open step keeps its age also where its record follows another reason of the same category
    asks = replace(STORED, category="needs_decision", reason="question", hub_next="person", stands_since=STARTED)
    assert _store(asks, Attention("needs_decision", "assigned"), captured_at=captured).since == captured


def test_a_record_of_an_older_release_takes_its_own_beginning() -> None:
    older = replace(STORED, category="blocked", reason="session_failed", hub_next=None)
    found = _store(older, Attention("blocked", "session_failed"), task_state="failed")
    assert (found.since, found.stands_since) == (STARTED, STARTED)


@pytest.mark.parametrize(("minutes", "began"), [(1, AT - timedelta(minutes=1)), (30, AT)])
def test_only_a_silence_no_pass_has_seen_yet_began_before(minutes: int, began: datetime) -> None:
    """A device silent for half an hour was seen while something else of the task still worked."""
    silent = AT - timedelta(minutes=minutes)
    record = Attention("unknown", "device_silent")
    found = _store(STORED, record, task_state="unknown", silent_since=silent, waits_since=silent)
    assert (found.hub_next, found.since, found.stands_since) == ("unknown", silent, began)


@pytest.mark.parametrize(
    ("before", "after", "begins"),
    [
        # a wait that ends by itself begins with its own reason, and what follows it with its end
        (("blocked", "quota_wait", "continues"), Attention("blocked", "urgency_hold"), True),
        (("pending", "starting", "continues"), Attention("blocked", "session_failed"), True),
        (("blocked", "quota_wait", "continues"), Attention("blocked", "session_failed"), True),
        (("blocked", "session_failed", "person"), Attention("blocked", "quota_wait"), True),
        # so does each of two reasons a person has to act on
        (("blocked", "session_failed", "person"), Attention("blocked", "guest_error"), True),
        (("needs_decision", "question", "person"), Attention("needs_decision", "approval"), True),
        # the same reason goes on, also for another object
        (("blocked", "quota_wait", "continues"), Attention("blocked", "quota_wait"), False),
        (("needs_decision", "question", "person"), Attention("needs_decision", "question", "operation", MAIN), False),
    ],
)
def test_a_reason_begins_with_itself(before: tuple[str, str, str], after: Attention, begins: bool) -> None:
    """KONZEPT E-106; the standstill itself goes on."""
    category, reason, step = before
    current = replace(
        STORED, category=category, reason=reason, hub_next=step, stands_since=STARTED, cause_since=STARTED
    )
    found = _store(current, after)
    assert found.since == (AT if begins else STARTED)
    assert (found.stands_since, found.cause_since) == (STARTED, STARTED)


@pytest.mark.parametrize(
    ("reason", "task_state"),
    [
        ("queued", "scheduling"),
        ("starting", "starting"),
        ("operation", "pending"),
        ("test_vm", "pending"),
        ("subagent", "pending"),
    ],
)
def test_a_wait_and_the_work_around_it_each_begin_with_themselves(reason: str, task_state: str) -> None:
    """KONZEPT E-106: the wait keeps its own beginning, also one from before the work beside it ended (ADR-4759), the
    standstill begins with the end of that work, and the work after the wait begins now."""
    asked = AT - timedelta(minutes=5)
    waits = _store(STORED, Attention("pending", reason), task_state=task_state, waits_since=asked)
    assert (waits.hub_next, waits.since, waits.seq) == ("continues", asked, STORED.seq + 1)
    assert (waits.stands_since, waits.cause_since) == (AT, AT)
    older = replace(waits, stands_since=STARTED, cause_since=STARTED)
    works = _store(older, Attention("working", "working"), task_state="working")
    assert (works.hub_next, works.since, works.seq) == ("works", AT, waits.seq + 1)
    assert (works.stands_since, works.cause_since) == (None, None)
    # what goes on keeps its beginning
    again = _store(older, Attention("pending", reason), task_state=task_state, waits_since=asked)
    assert (again.since, again.stands_since, again.seq) == (asked, STARTED, waits.seq)
    assert _store(STORED, Attention("working", "working"), task_state="working").since == STARTED


def test_a_waiting_prompt_begins_with_itself_or_with_the_end_of_its_turn() -> None:
    """ADR-4783: the wait of a resting task begins with its prompt, with the end of the turn the prompt came in, and
    anew after a later turn; another prompt beside it moves nothing."""
    ended, came = AT - timedelta(minutes=30), AT - timedelta(minutes=10)
    record = Attention("pending", "device")
    rests = replace(STORED, category="done", reason="idle", hub_next="nothing", stands_since=ended)
    waits = _store(rests, record, state_at=ended, prompt_at=came, prompt_waits=True)
    assert (waits.since, waits.seq, waits.hub_next) == (came, rests.seq + 1, "continues")
    assert waits.stands_since == ended  # the standstill began with the rest
    second = _store(waits, record, state_at=ended, prompt_at=AT, prompt_waits=True)
    assert (second.since, second.seq) == (came, waits.seq)
    for sent in (STARTED, None):
        assert _store(STORED, record, state_at=ended, prompt_at=sent, prompt_waits=True).since == ended
    later = _store(waits, record, state_at=AT, prompt_at=came, prompt_waits=True)
    assert (later.since, later.seq) == (AT, waits.seq)
    # the same cause of a task that waits for a failed device keeps the beginning of that wait
    failed = _store(rests, record, task_state="pending", waits_since=STARTED, prompt_at=came)
    assert failed.since == STARTED


def test_the_next_steps_of_a_record_are_exactly_those_the_derivation_gives() -> None:
    """`NEXT_STEPS`, by which the job finds a record a hub of the release before wrote: a step left out there would
    have the job derive the same record every minute, one too many would leave a contradiction standing."""
    flags = ("prompt_waits", "closes", "pull_open")
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in (*reasons, "a_later_reason"):
            if reason == "closed":
                continue
            found = set()
            states = ["idle"] if category == "done" else ["scheduling", "starting", "working", "idle", "failed"]
            for values in product((False, True), repeat=len(flags)):
                facts: dict[str, Any] = dict(zip(flags, values, strict=True))
                if reason in ("idle", "unstarted") and facts["pull_open"]:
                    continue  # derived only without an open pull request
                for state, silent in product(states, (None, AT)):
                    found.add(_next(Attention(category, reason), state, silent_since=silent, **facts))
            steps = NEXT_STEPS[category]
            assert found == set(steps.get(reason, steps[""])), (category, reason)


def test_a_wake_begins_with_the_end_of_its_step_also_once_the_hub_gave_it_up() -> None:
    """ADR-4685: both reasons of the wake and the reason after a wake in vain name the end of the step; any other
    reason after it begins with its own, and another wait beside a wake is not taken for it."""
    ended = AT - timedelta(minutes=5)
    rests = replace(STORED, category="done", reason="idle", hub_next="nothing", stands_since=STARTED)
    pending = _store(rests, Attention("blocked", "wake_pending"), wake_since=ended)
    assert (pending.since, pending.seq, pending.stands_since) == (ended, rests.seq + 1, STARTED)
    unknown = _store(pending, Attention("blocked", "wake_unknown"), wake_since=ended, silent_since=AT)
    assert (unknown.since, unknown.hub_next) == (ended, "unknown")
    for wait in (pending, unknown):
        assert _store(wait, Attention("blocked", "wake_undelivered")).since == ended
        assert _store(wait, Attention("blocked", "conflict_untold")).since == AT
        assert _store(wait, Attention("blocked", "quota_wait", wait_until=AT), wake_since=ended).since == AT


@pytest.mark.parametrize("reason", ["ended_early", "end_unchecked", "result_unread", "files_unsaved"])
def test_an_end_the_hub_cannot_prove_begins_with_the_end_of_the_turn(reason: str) -> None:
    """ADR-4681: not with the pass that looked; the standstill began with the rest and goes on."""
    ended = AT - timedelta(minutes=16)
    rests = replace(STORED, category="done", reason="idle", hub_next="nothing", stands_since=ended, cause_since=ended)
    record = Attention("blocked", reason, "session", MAIN)
    found = _store(rests, record, state_at=ended)
    assert (found.since, found.seq, found.stands_since) == (ended, rests.seq + 1, ended)
    again = _store(found, record, state_at=ended)
    assert (again.since, again.seq) == (ended, found.seq)


def test_a_silent_device_begins_with_its_silence_and_what_follows_it_with_itself() -> None:
    """ADR-1517 section 10: the silence began before the hub could tell; the standstill began before it as well."""
    began = AT - timedelta(minutes=70)
    rests = replace(STORED, category="done", reason="pull_draft", hub_next="watches_pull", stands_since=STARTED)
    unheard = Attention("blocked", "pulls_unheard", "session", MAIN)
    silent = _store(rests, unheard, pulls_unheard=began)
    assert (silent.since, silent.seq, silent.hub_next) == (began, rests.seq + 1, "unknown")
    assert silent.stands_since == STARTED
    again = _store(silent, unheard, pulls_unheard=began)
    assert (again.since, again.seq) == (began, silent.seq)
    used_up = _store(silent, Attention("blocked", "pulls_unfinished", "session", MAIN))
    assert (used_up.since, used_up.hub_next, used_up.stands_since) == (AT, "person", STARTED)


def test_a_test_the_hub_cannot_see_is_neither_work_nor_a_standstill() -> None:
    untold: dict[str, Any] = {"task_state": "unknown", "task_reason": "test_unreported"}
    found = _store(STORED, Attention("unknown", "test_unreported"), **untold)
    assert (found.hub_next, found.stands_since, found.cause_since) == ("unknown", None, None)
    # a refused operation the record names beside it does not make it a standstill either
    refused = _store(STORED, Attention("blocked", "operation_refused"), **untold)
    assert (refused.hub_next, refused.stands_since) == ("person", None)
    waits = _store(found, Attention("pending", "test_vm"), task_state="pending")
    assert (waits.hub_next, waits.stands_since) == ("continues", AT)


@pytest.mark.parametrize("reason", ["test_vm", "subagent"])
def test_the_wait_for_a_test_machine_or_a_helper_names_the_cause(reason: str) -> None:
    """After another named wait it is the same standstill, after a rest without a reason another cause."""
    named = replace(
        STORED, category="pending", reason="queued", hub_next="continues", stands_since=STARTED, cause_since=STARTED
    )
    rests = replace(named, category="done", reason="idle", hub_next="nothing")
    for before, cause in ((named, STARTED), (rests, AT)):
        found = _store(before, Attention("pending", reason), task_state="pending")
        assert (found.since, found.stands_since, found.cause_since) == (AT, STARTED, cause)
