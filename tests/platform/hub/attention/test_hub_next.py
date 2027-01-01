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
        (Attention("working", "working"), "working", {"turn_runs": True, "pull_open": True}, "works"),
        (Attention("working", "subagents"), "working", {"turn_runs": True}, "works"),
        (Attention("working", "operation"), "working", {"machine_runs": True}, "works"),
        # a task that only waits for a test machine, a subagent's start or something else: no work
        (Attention("working", "test_wait"), "working", {"test_waits": True}, "continues"),
        (Attention("working", "subagent_wait"), "working", {"subagent_starts": True}, "continues"),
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
        (Attention("needs_decision", "question"), "working", {"turn_runs": True}, "person"),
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
        (Attention("done", "idle"), "idle", {"prompt_waits": True}, "continues"),
        (Attention("done", "pull_checks_red"), "idle", {"prompt_waits": True, "pull_open": True}, "continues"),
        (Attention("done", "idle"), "idle", {"prompt_waits": True, "silent_since": AT}, "unknown"),
        (Attention("done", "idle"), "idle", {"closes": True}, "continues"),
        # an operation of a resting task runs on a silent device; who has the pull request is known all the same
        (Attention("done", "idle"), "idle", {"silent_since": AT}, "unknown"),
        (Attention("done", "pull_checks_red"), "idle", {"silent_since": AT, "pull_open": True}, "unknown"),
        (Attention("done", "pull_hub_merge"), "idle", {"silent_since": AT, "pull_open": True}, "merges"),
        (Attention("done", "pull_person"), "idle", {"silent_since": AT, "pull_open": True}, "person"),
        (Attention("done", "unstarted"), "idle", {}, "nothing"),
        (Attention("done", "closed"), "closed", {}, None),
    ],
)
def test_the_next_step_of_the_hub(
    record: Attention, task_state: str, facts: dict[str, Any], expected: str | None
) -> None:
    assert _next(record, task_state, **facts) == expected


@pytest.mark.parametrize(
    ("field", "reason", "beside"),
    [("github_wait_until", "github_wait", "github_wait"), ("retry_until", "model_retry", "working")],
)
def test_a_wait_beside_something_that_works_is_work_and_alone_a_wait(field: str, reason: str, beside: str) -> None:
    """KONZEPT E-106: category, state word, overview, situation, task state and next step tell the same. A task that
    works beside a continuation shows its work (ADR-4686), one beside GitHub's quota names the wait."""
    working = ("working", "working", "working", "working", "working", "works")
    waiting = ("blocked", "paused", "no_agent", "paused", "noagent", "continues")
    for task_state, facts, expected in (
        ("working", {"turn_runs": True, "main_working": True}, working),
        ("idle", {}, waiting),
    ):
        given: dict[str, Any] = {field: AT, **facts}
        inputs = Inputs(task_state, None, main_id=MAIN, main_state="idle", **given)
        record = derive(inputs)
        named = reason if expected is waiting else beside
        assert (record.reason, record.wait_until) == (named, AT if named == reason else None)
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
        assert ((record.category, record.reason) in QUIET_WAITS) is (expected is waiting)


def test_an_action_that_waits_for_github_is_a_wait_also_while_the_task_counts_as_working() -> None:
    """A machine that works beside the wait makes it work, the open action alone does not (ADR-4783)."""
    for facts, category, step in (({}, "blocked", "continues"), ({"machine_runs": True}, "working", "works")):
        inputs = Inputs("working", None, main_id=MAIN, main_state="idle", github_wait_until=AT, **facts)
        record = derive(inputs)
        assert (record.category, record.reason, hub_next(inputs, record)) == (category, "github_wait", step)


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
                    # no device is silent but the one the reason itself names (ADR-1517 section 10)
                    assert (found == "unknown") is (reason == "pulls_unheard"), (category, reason)


def test_the_reasons_that_name_no_cause_say_that_a_task_rests_or_works() -> None:
    """A wait names its cause, also the one for a test machine or a helper's start; what says that something works hides
    it once nothing does (a helper that waits for model quota, an operation that waits for a check)."""
    says_work = {"working", "operation", "subagents"}
    assert UNNAMED_REASONS & set(CATEGORIES["working"][1]) == says_work
    assert set(CATEGORIES["done"][1]) > UNNAMED_REASONS - says_work


STARTED = AT - timedelta(hours=2)
STORED = store.Stored(
    MAIN, MAIN, MAIN, "working", "working", None, None, STARTED, 3, 0, 0, hub_next="works", stands_since=None
)
"""A record two hours old whose task works."""


def _store(current: store.Stored, record: Attention, *, state_at: datetime = AT, **facts: Any) -> store.Stored:
    """The record the hub stores at `AT` in place of `current`."""
    captured = facts.pop("captured_at", None)
    read = store.Read(Inputs(facts.pop("task_state", "idle"), None, main_id=MAIN, **facts), 0, 0, state_at, captured)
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
    found = _store(STORED, Attention("working", "working"), task_state="working", silent_since=silent)
    assert (found.hub_next, found.since, found.stands_since) == ("unknown", silent, began)


@pytest.mark.parametrize(
    ("before", "after", "begins"),
    [
        # a wait that ends by itself begins with its own reason, and what follows it with its end
        (("blocked", "quota_wait", "continues"), Attention("blocked", "urgency_hold"), True),
        (("working", "queued", "continues"), Attention("working", "starting"), True),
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
    found = _store(current, after, task_state="starting" if after.reason == "starting" else "idle")
    assert found.since == (AT if begins else STARTED)
    assert (found.stands_since, found.cause_since) == (STARTED, STARTED)


@pytest.mark.parametrize(
    ("reason", "task_state"),
    [
        ("queued", "scheduling"),
        ("starting", "starting"),
        ("operation", "working"),
        ("subagents", "working"),
        ("test_wait", "working"),
        ("subagent_wait", "working"),
    ],
)
def test_a_wait_and_the_work_around_it_each_begin_with_themselves(reason: str, task_state: str) -> None:
    """KONZEPT E-106, all inside the category `working`: the wait after work begins now, and so does the work after the
    wait; the phase is no new occasion, and only the wait is a standstill."""
    waits = _store(STORED, Attention("working", reason), task_state=task_state)
    assert (waits.hub_next, waits.since, waits.seq) == ("continues", AT, STORED.seq)
    assert (waits.stands_since, waits.cause_since) == (AT, AT)
    older = replace(waits, since=STARTED, stands_since=STARTED, cause_since=STARTED)
    works = _store(older, Attention("working", "working"), task_state="working", turn_runs=True)
    assert (works.hub_next, works.since, works.seq) == ("works", AT, STORED.seq)
    assert (works.stands_since, works.cause_since) == (None, None)
    # what goes on keeps its beginning
    assert _store(older, Attention("working", reason), task_state=task_state).since == STARTED
    assert _store(STORED, Attention("working", "working"), task_state="working", turn_runs=True).since == STARTED


def test_the_next_steps_of_a_record_are_exactly_those_the_derivation_gives() -> None:
    """`NEXT_STEPS`, by which the job finds a record a hub of the release before wrote: a step left out there would
    have the job derive the same record every minute, one too many would leave a contradiction standing."""
    flags = ("turn_runs", "prompt_waits", "run_untold", "pull_open")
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
        assert _store(wait, Attention("blocked", "github_wait", wait_until=AT), wake_since=ended).since == AT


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
    record = Attention("working", "operation")
    assert _next(record, "working", run_untold=True) == "unknown"
    assert _next(record, "working", run_untold=True, turn_runs=True) == "works"
    assert _next(Attention("working", "queued"), "scheduling", run_untold=True) == "continues"
    assert _next(Attention("blocked", "quota_wait"), "working", run_untold=True) == "continues"
    found = _store(STORED, record, task_state="working", run_untold=True)
    assert (found.hub_next, found.stands_since, found.cause_since) == ("unknown", None, None)
    waits = _store(found, record, task_state="working")
    assert (waits.hub_next, waits.stands_since) == ("continues", AT)


@pytest.mark.parametrize("reason", ["subagents", "operation"])
def test_a_reason_that_says_that_something_works_begins_a_cause_without_a_name(reason: str) -> None:
    """A named wait before it is another cause: the record says that the helper or the operation works."""
    named = replace(STORED, reason="queued", hub_next="continues", stands_since=STARTED, cause_since=STARTED)
    found = _store(named, Attention("working", reason), task_state="working")
    assert (found.stands_since, found.cause_since) == (STARTED, AT)


@pytest.mark.parametrize("reason", ["test_wait", "subagent_wait"])
def test_the_wait_for_a_test_machine_or_a_helper_names_the_cause(reason: str) -> None:
    """After another named wait it is the same standstill."""
    named = replace(STORED, reason="queued", hub_next="continues", stands_since=STARTED, cause_since=STARTED)
    found = _store(named, Attention("working", reason), task_state="working")
    assert (found.since, found.stands_since, found.cause_since) == (AT, STARTED, STARTED)


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        ({"turn_runs": True, "main_working": True}, "working"),
        ({"turn_runs": True, "subagent_working": True}, "subagents"),
        ({"machine_runs": True}, "operation"),
        ({"machine_runs": True, "turn_runs": True, "main_working": True}, "operation"),
        ({}, "operation"),
    ],
)
def test_the_record_beside_a_running_operation_names_what_runs(facts: dict[str, Any], reason: str) -> None:
    """An operation that only waits is not named while a turn runs, and a task that works stands nowhere."""
    inputs = Inputs("working", None, main_id=MAIN, main_state="idle", operation_running=True, **facts)
    assert derive(inputs) == Attention("working", reason)
    found = _store(STORED, derive(inputs), task_state="working", operation_running=True, **facts)
    works = bool(facts)
    assert found.hub_next == ("works" if works else "continues")
    assert (found.stands_since is None, found.cause_since is None) == (works, works)
