"""U-HUB-supervision-rules: the pure decision and text of the hub's supervision (ADR-1490;
`agent_hub.supervision.rules`, `agent_hub.supervision.texts`), every branch."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.coordinator import texts as coordinator_texts
from agent_hub.supervision import facts, rules, texts
from agent_hub.supervision.rules import Case, Decision, Facts, Pull, Row

NOW = datetime(2026, 12, 17, 16, 30, tzinfo=UTC)
PERSON = NOW - timedelta(minutes=10)
ENDED = NOW - timedelta(minutes=8)
SESSION = UUID(int=7)
OPEN = Pull(UUID(int=1), "invented-org/invented-backend", 7026, "b" * 40, None, None)
DONE = Pull(UUID(int=2), "invented-org/invented-app", 2184, "a" * 40, "no_defect", "no_defect")
FOUND = Case(rules.key_of([OPEN]), (OPEN,))


def _facts(**changes: Any) -> Facts:
    base = Facts(
        task_open=True,
        coordinator=False,
        session_id=SESSION,
        session_state="idle",
        person_at=PERSON,
        turn_ended_at=ENDED,
        stopped=False,
        interrupted=False,
        attention=("needs_decision", "merge"),
        running=False,
        pulls=(OPEN, DONE),
        unread=False,
    )
    return replace(base, **changes)


def _row(event: str, *, key: str | None = None, at: datetime = ENDED, **fields: Any) -> Row:
    values: dict[str, Any] = {
        "id": UUID(int=100 + len(event)),
        "event": event,
        "key": key or rules.key_of([OPEN]),
        "person_at": PERSON,
        "session_id": SESSION,
        "at": at,
    }
    values.update(fields)
    return Row(**values)


def test_only_a_review_2_of_the_policy_s_model_counts_for_the_supervision() -> None:
    """Review 1 of #1947 on d6c41f2: a clean Review 2 of another model than the policy's, which the guard and
    auto-merge refuse, left the head finished for the supervision. It counts a Review 2 as the coordinator does
    (`facts.review2_of`): where the policy names the model of the base the newest Review 2 counts only when it is of
    that model or invalid, and no older one stands in for it (Review 1 of #1947 on c8a6164: as the guard chooses)."""
    model = coordinator_texts.review2_model("DFXswiss/agent", "develop")
    assert model is not None
    other = [["no_defect", "another-model", "true"]]
    agent = ("DFXswiss/agent", "develop")
    assert facts.review2_of(*agent, other) == (None, False)  # no Review 2 of the head: unfinished
    assert facts.review2_of(*agent, [*other, ["no_defect", model, "true"]]) == (None, False)  # the newest decides
    assert facts.review2_of(*agent, [["defects", model, "true"], *other]) == ("defects", False)
    assert facts.review2_of(*agent, [["invalid", None, "true"], *other]) == ("invalid", False)
    assert facts.review2_of("invented-org/invented-app", "develop", other) == ("no_defect", False)  # no policy model
    assert facts.review2_of("DFXswiss/agent", None, other) == ("no_defect", False)  # no base known
    assert facts.review2_of(*agent, []) == (None, False)
    # Review 1 of #1947 on e087fb9: a row stored before its model was read counts as no Review 2, and the pull request
    # is unread, so the supervision takes no case on it until the reader read it once more
    assert facts.review2_of(*agent, [["no_defect", None, "false"]]) == (None, True)
    assert facts.review2_of(*agent, [["no_defect", None, "true"]]) == (None, False)  # read: the lanes name none alike
    # an older Review 2 of the model does not stand in for a newest one whose model is not read yet
    assert facts.review2_of(*agent, [["no_defect", None, "false"], ["no_defect", model, "true"]]) == (None, True)
    assert facts.review2_of(*agent, [["no_defect", model, "true"], ["no_defect", None, "false"]]) == (
        "no_defect",
        False,
    )
    assert facts.review2_of(*agent, [["invalid", None, "false"]]) == ("invalid", False)


def test_a_pull_request_is_finished_only_with_both_clean_reviews_of_its_head() -> None:
    assert OPEN.unfinished
    assert not DONE.unfinished
    assert replace(DONE, review2="defects").unfinished
    assert OPEN.json() == {"id": str(OPEN.pull_id), "head": "b" * 40, "review1": None, "review2": None}
    assert rules.key_of([OPEN, DONE]) == rules.key_of([DONE, OPEN])  # the order does not matter
    assert rules.key_of([OPEN]) != rules.key_of([replace(OPEN, head="c" * 40)])  # a new head is a new case


@pytest.mark.parametrize(
    "changes",
    [
        {"task_open": False},
        {"coordinator": True},
        {"stopped": True},
        {"interrupted": True},
        {"person_at": None},
        {"pulls": (DONE,)},
        {"pulls": ()},
    ],
)
def test_resolved(changes: dict[str, object]) -> None:
    assert rules.case(_facts(**changes), NOW) == rules.RESOLVED


@pytest.mark.parametrize(
    "changes",
    [
        {"session_state": "working"},
        {"session_state": "stopping"},
        {"turn_ended_at": None},
        {"turn_ended_at": PERSON},  # the newest input of a person came after the turn: it comes first
        {"running": True},
        {"attention": ("needs_decision", "question")},
        {"attention": ("needs_decision", "approval")},
        {"attention": ("blocked", "operation_refused")},
        {"attention": ("needs_decision", "credit_empty")},
        {"turn_ended_at": NOW - rules.GRACE + timedelta(seconds=1)},
        {"unread": True},
        {"pulls": (), "unread": True},
        {"turn_ended_at": None, "unread": True},
        {"turn_ended_at": NOW - rules.READ_BOUND + timedelta(seconds=1), "unread": True},
    ],
)
def test_wait(changes: dict[str, object]) -> None:
    assert rules.case(_facts(**changes), NOW) == rules.WAIT


def test_an_unread_pull_request_holds_the_decision_only_until_its_bound() -> None:
    """A reader that is not configured or keeps failing never holds a task for good: after `READ_BOUND` the stored
    state decides."""
    late = {"person_at": NOW - rules.READ_BOUND - timedelta(minutes=2), "turn_ended_at": NOW - rules.READ_BOUND}
    assert rules.case(_facts(unread=True, **late), NOW) == FOUND
    assert rules.case(_facts(unread=True, pulls=(DONE,), **late), NOW) == rules.RESOLVED


@pytest.mark.parametrize("attention", sorted(rules.QUIET))
def test_a_case_names_only_the_unfinished_pull_requests(attention: tuple[str, str]) -> None:
    for state in rules.TURN_ENDED:
        found = rules.case(_facts(attention=attention, session_state=state), NOW)
        assert found == Case(rules.key_of([OPEN]), (OPEN,))


def test_decide_wakes_once_then_waits_for_the_delivery_and_escalates_an_undelivered_wake() -> None:
    assert rules.decide(_facts(), [], NOW) == Decision(rules.WOKEN, case=Case(rules.key_of([OPEN]), (OPEN,)))
    # the turn the wake follows ended before the wake, and no turn ended after it
    person, ended = NOW - timedelta(minutes=30), NOW - timedelta(minutes=20)
    facts = _facts(person_at=person, turn_ended_at=ended)
    woken = _row(rules.WOKEN, at=NOW - rules.DELIVERY_BOUND + timedelta(seconds=1), person_at=person)
    assert rules.decide(facts, [woken], NOW) is None
    late = replace(woken, at=NOW - rules.DELIVERY_BOUND)
    assert rules.decide(facts, [late], NOW) == Decision(rules.ESCALATED, rules.UNDELIVERED, FOUND)
    same = replace(woken, at=ended)  # a turn end at the wake's own time is no turn after it
    assert rules.decide(facts, [same], NOW) == Decision(rules.ESCALATED, rules.UNDELIVERED, FOUND)


def test_decide_escalates_a_delivered_wake_without_progress_once() -> None:
    woken = _row(rules.WOKEN, at=ENDED - timedelta(minutes=3))
    delivered = _row(rules.DELIVERED, at=ENDED - timedelta(minutes=2), id=UUID(int=200), wake_id=woken.id)
    assert rules.decide(_facts(), [woken, delivered], NOW) == Decision(rules.ESCALATED, rules.NO_PROGRESS, FOUND)
    # a report that failed is repeated after the turn the wake started: its late time is no bound of that turn
    late = replace(delivered, at=ENDED + timedelta(seconds=1))
    assert rules.decide(_facts(), [woken, late], NOW) == Decision(rules.ESCALATED, rules.NO_PROGRESS, FOUND)
    # a turn that ended after the wake is judged also while no delivery was reported, even before the bound
    assert rules.decide(_facts(), [woken], NOW) == Decision(rules.ESCALATED, rules.NO_PROGRESS, FOUND)
    # the wake's own turn has not ended yet: delivered, no turn end after the wake, nothing to decide
    before = replace(woken, at=ENDED + timedelta(seconds=1))
    delivered_before = replace(delivered, at=ENDED + timedelta(seconds=2), wake_id=before.id)
    assert rules.decide(_facts(), [before, delivered_before], NOW + rules.DELIVERY_BOUND) is None
    escalated = _row(rules.ESCALATED, reason=rules.NO_PROGRESS, id=UUID(int=300))
    assert rules.decide(_facts(), [woken, delivered, escalated], NOW) is None  # never twice
    other = _row(rules.ESCALATED, key="0" * 64, reason=rules.SPENT, id=UUID(int=301))
    assert rules.decide(_facts(), [woken, delivered, other], NOW) == Decision(rules.ESCALATED, rules.NO_PROGRESS, FOUND)


def test_decide_counts_wakes_per_input_of_a_person() -> None:
    first = _row(rules.WOKEN, key="1" * 64)
    second = _row(rules.WOKEN, key="2" * 64, id=UUID(int=201))
    assert rules.decide(_facts(), [first, second], NOW) == Decision(rules.ESCALATED, rules.SPENT, FOUND)
    older = [replace(first, person_at=PERSON - timedelta(hours=1)), replace(second, person_at=None)]
    assert rules.decide(_facts(), older, NOW) == Decision(rules.WOKEN, case=FOUND)
    # an escalation of the same case under an older input is no reason to keep quiet under the new one
    stale = _row(rules.ESCALATED, reason=rules.NO_PROGRESS, person_at=PERSON - timedelta(hours=1))
    assert rules.decide(_facts(), [stale], NOW) == Decision(rules.WOKEN, case=FOUND)


def test_decide_clears_only_an_escalation_and_never_while_it_waits() -> None:
    escalated = _row(rules.ESCALATED, reason=rules.NO_PROGRESS)
    assert rules.decide(_facts(pulls=(DONE,)), [escalated], NOW) == Decision(rules.CLEARED)
    assert rules.decide(_facts(pulls=(DONE,)), [], NOW) is None
    assert rules.decide(_facts(session_state="working"), [escalated], NOW) is None


@pytest.mark.parametrize(
    "changes", [{"pulls": (DONE,)}, {"task_open": False}, {"stopped": True}, {"coordinator": True}]
)
def test_decide_ends_a_wake_whose_case_resolved_once(changes: dict[str, object]) -> None:
    """Review 1 finding 2 of #1490: a wake whose case resolved is ended by a `resolved` row, so it is no longer listed
    and the task no longer a candidate; an ended wake, a cleared escalation and a delivery alone end nothing more."""
    woken = _row(rules.WOKEN)
    assert rules.decide(_facts(**changes), [woken], NOW) == Decision(rules.ENDED)
    delivered = _row(rules.DELIVERED, id=UUID(int=200), wake_id=woken.id, at=ENDED + timedelta(seconds=1))
    assert rules.decide(_facts(**changes), [woken, delivered], NOW) == Decision(rules.ENDED)
    ended = _row(rules.ENDED, id=UUID(int=300), at=ENDED + timedelta(minutes=1))
    assert rules.decide(_facts(**changes), [woken, ended], NOW) is None
    cleared = _row(rules.CLEARED, id=UUID(int=301))
    assert rules.decide(_facts(**changes), [cleared], NOW) is None
    assert rules.decide(_facts(**changes), [delivered], NOW) is None


def test_an_ended_wake_is_never_woken_again_for_its_heads_but_a_new_head_is() -> None:
    """After a `resolved` row the same unfinished heads under the same input of a person are neither woken again nor
    escalated (the wake was never handed after its end and is no longer listed); a new head wakes anew."""
    person, ended = NOW - timedelta(minutes=30), NOW - timedelta(minutes=20)
    facts = _facts(person_at=person, turn_ended_at=ended)
    woken = _row(rules.WOKEN, at=ended + timedelta(minutes=1), person_at=person)
    end = _row(rules.ENDED, id=UUID(int=300), at=ended + timedelta(minutes=2), person_at=person)
    assert rules.decide(facts, [woken, end], NOW) is None  # after the bound: no `undelivered`, no second wake
    older = replace(end, person_at=PERSON - timedelta(hours=1))  # an end under another input ends nothing here
    assert rules.decide(facts, [woken, older], NOW) == Decision(rules.ESCALATED, rules.UNDELIVERED, FOUND)
    other = replace(end, key="0" * 64)  # nor one of other heads
    assert rules.decide(facts, [woken, other], NOW) == Decision(rules.ESCALATED, rules.UNDELIVERED, FOUND)
    before = replace(end, at=woken.at - timedelta(seconds=1))  # nor one before the wake
    assert rules.decide(facts, [woken, before], NOW) == Decision(rules.ESCALATED, rules.UNDELIVERED, FOUND)
    later = _facts(person_at=person, turn_ended_at=NOW - rules.GRACE)  # a turn ended after the ended wake: nothing
    assert rules.decide(later, [woken, end], NOW) is None
    assert rules.decide(later, [woken], NOW) == Decision(rules.ESCALATED, rules.NO_PROGRESS, FOUND)  # without the end
    moved = replace(OPEN, head="c" * 40)
    assert rules.decide(replace(facts, pulls=(moved, DONE)), [woken, end], NOW) == Decision(
        rules.WOKEN, case=Case(rules.key_of([moved]), (moved,))
    )


def test_a_delivery_reported_after_the_escalation_never_takes_its_place() -> None:
    # the device listed the wake just before the sweep escalated it, and its report came after the escalation
    woken = _row(rules.WOKEN, at=ENDED - timedelta(minutes=3))
    escalated = _row(rules.ESCALATED, reason=rules.NO_PROGRESS, id=UUID(int=300), at=ENDED + timedelta(minutes=1))
    late = _row(rules.DELIVERED, id=UUID(int=200), wake_id=woken.id, at=ENDED + timedelta(minutes=2))
    assert rules.newest([woken, escalated, late]) == escalated
    assert rules.newest([late]) is None
    assert rules.newest([]) is None
    assert rules.decide(_facts(), [woken, escalated, late], NOW) is None  # one escalation per case
    assert rules.decide(_facts(pulls=(DONE,)), [woken, escalated, late], NOW) == Decision(rules.CLEARED)


def test_a_cleared_escalation_is_never_escalated_again_for_the_same_case() -> None:
    """Review 2 finding 6 of #1490: after `cleared` the same heads under the same input of a person come back
    unfinished; the escalation counts wherever it stands in the rows, so neither a wake nor a second escalation
    follows (one escalation per case), while a new head and a new input of a person are new cases."""
    woken = _row(rules.WOKEN, at=ENDED - timedelta(minutes=3))
    delivered = _row(rules.DELIVERED, id=UUID(int=200), wake_id=woken.id, at=ENDED - timedelta(minutes=2))
    escalated = _row(rules.ESCALATED, reason=rules.NO_PROGRESS, id=UUID(int=300), at=ENDED + timedelta(minutes=1))
    cleared = _row(rules.CLEARED, id=UUID(int=301), at=ENDED + timedelta(minutes=2))
    rows = [woken, delivered, escalated, cleared]
    assert rules.decide(_facts(), rows, NOW) is None  # the case is back: no second escalation, no flip
    assert rules.decide(_facts(), [*rows, replace(cleared, id=UUID(int=302))], NOW) is None
    assert rules.decide(_facts(pulls=(DONE,)), rows, NOW) is None  # resolved again: nothing open to clear
    spent = replace(escalated, reason=rules.SPENT)
    assert rules.decide(_facts(), [spent, cleared], NOW) is None  # without a wake of the key as well
    moved = replace(OPEN, head="c" * 40)
    assert rules.decide(_facts(pulls=(moved, DONE)), rows, NOW) == Decision(
        rules.WOKEN, case=Case(rules.key_of([moved]), (moved,))
    )
    newer = PERSON + timedelta(minutes=1)
    assert rules.decide(_facts(person_at=newer), rows, NOW) == Decision(rules.WOKEN, case=FOUND)


def test_a_conflict_that_is_not_current_holds_the_decision_until_the_bound() -> None:
    """Review 2 finding 7 of #1490: every push to the base makes a stored conflict not current until GitHub answers
    again; the head holds the decision instead of being woken for, and after `READ_BOUND` the stored conflict leaves
    it out as a current one does (`facts` never lists a current conflict)."""
    held = replace(OPEN, conflicted=True)
    assert rules.case(_facts(pulls=(held, DONE)), NOW) == rules.WAIT
    assert rules.decide(_facts(pulls=(held, DONE)), [], NOW) is None
    assert rules.case(_facts(pulls=(held, OPEN)), NOW) == rules.WAIT  # it holds the other heads too
    assert rules.case(_facts(pulls=(replace(held, guarded=True), DONE)), NOW) == rules.RESOLVED  # the guard's head
    finished = replace(DONE, conflicted=True)
    assert rules.case(_facts(pulls=(finished, OPEN)), NOW) == FOUND  # a reviewed head holds nothing
    late = {"person_at": NOW - rules.READ_BOUND - timedelta(minutes=2), "turn_ended_at": NOW - rules.READ_BOUND}
    assert rules.case(_facts(pulls=(held, DONE), **late), NOW) == rules.RESOLVED
    assert rules.case(_facts(pulls=(held, OPEN), **late), NOW) == FOUND
    assert rules.case(_facts(pulls=(OPEN, DONE)), NOW) == FOUND  # GitHub answered clean: a case


def test_the_text_names_each_head_and_what_is_missing() -> None:
    def named(pull: Pull, **changes: object) -> dict[str, object]:
        return {**pull.json(), "repo": pull.repo, "number": pull.number, **changes}

    pulls = [
        named(OPEN),
        named(DONE, review2="defects"),
        named(DONE, number=1, review1="invalid", review2=3),
    ]
    found = texts.text(pulls)
    assert "- invented-org/invented-backend#7026 at head bbbbbbbb: Review 1 missing, Review 2 missing." in found
    assert "- invented-org/invented-app#2184 at head aaaaaaaa: Review 2 reports defects." in found
    assert "- invented-org/invented-app#1 at head aaaaaaaa: Review 1 is not valid, Review 2 missing." in found
    assert "draft only, no merge" in found
    assert "say so in one sentence with the reason" in found
    assert "\n" not in texts.LINE
