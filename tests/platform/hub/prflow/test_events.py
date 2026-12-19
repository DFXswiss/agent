"""U-HUB-prflow events: the fold of duplicate, out-of-order, lost and hostile events into one view per pull request
(ADR-1661 section 3; `agent_hub.prflow.events`), without a database."""

from __future__ import annotations

import itertools
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.prflow import events
from agent_hub.prflow.events import Event, OutOfForm, View, fold, parse, reconcile

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
REPO = "invented-org/invented-core"
HEAD = "a" * 40
NEXT = "b" * 40
THIRD = "c" * 40


def view(**changes: Any) -> View:
    base = View(
        repo=REPO,
        number=7,
        head_sha=HEAD,
        base="develop",
        head_ref="feature",
        state="open",
        draft=True,
        fork=False,
        labels=(),
        at=NOW,
    )
    return replace(base, **changes)


_ids = itertools.count(1)


def event(kind: str = "pull_request", *, at: datetime = NOW, **changes: Any) -> Event:
    fields: dict[str, Any] = {"delivery": f"d-{next(_ids)}", "kind": kind, "repo": REPO, "number": 7, "at": at}
    fields.update(changes)
    if kind == "pull_request":
        for key, value in PULL.items():
            fields.setdefault(key, value)
    return parse(fields, now=NOW)


PULL: dict[str, Any] = {
    "head_sha": HEAD,
    "state": "open",
    "draft": True,
    "base": "develop",
    "head_ref": "feature",
    "fork": False,
    "labels": [],
}


def test_a_duplicate_delivery_changes_nothing() -> None:
    first = event(at=NOW + timedelta(seconds=1), head_sha=NEXT)
    folded = fold(view(), first)
    assert folded.outcome == "head_moved"
    again = fold(folded.view, first)
    assert again.outcome == "duplicate"
    assert again.view == folded.view


def test_an_older_pull_request_event_is_stale() -> None:
    newer = fold(view(), event(at=NOW + timedelta(seconds=10), head_sha=NEXT)).view
    folded = fold(newer, event(at=NOW + timedelta(seconds=5), head_sha=THIRD, draft=False))
    assert folded.outcome == "stale"
    assert folded.view.head_sha == NEXT
    assert folded.view.draft is True


def test_a_moved_head_keeps_the_head_it_left() -> None:
    folded = fold(view(touched=NOW), event(at=NOW + timedelta(seconds=1), head_sha=NEXT))
    assert folded.view.previous_head == HEAD
    assert folded.view.touched is None
    assert folded.view.version == 1


def test_a_check_of_an_old_head_changes_nothing() -> None:
    folded = fold(view(), event("check_run", head_sha=NEXT))
    assert folded.outcome == "old_head"
    assert folded.view.touched is None


def test_a_check_of_the_head_touches_the_view() -> None:
    folded = fold(view(), event("check_run", head_sha=HEAD, at=NOW + timedelta(seconds=3)))
    assert folded.outcome == "applied"
    assert folded.view.touched == NOW + timedelta(seconds=3)
    later = fold(folded.view, event("issue_comment", at=NOW + timedelta(seconds=1)))
    assert later.view.touched == NOW + timedelta(seconds=3)


def test_an_event_of_another_pull_request_is_foreign() -> None:
    other = parse({"delivery": "x", "kind": "status", "repo": REPO, "number": 8, "at": NOW}, now=NOW)
    assert fold(view(), other).outcome == "foreign"


def test_seen_is_bounded() -> None:
    current = view()
    for index in range(events.SEEN_LIMIT + 10):
        current = fold(current, event("status", at=NOW + timedelta(milliseconds=index))).view
    assert len(current.seen) == events.SEEN_LIMIT


def test_order_does_not_change_the_final_view() -> None:
    """Any order of the same deliveries, with duplicates, ends in the newest state in every field but `seen`,
    `version`, `touched` and `previous_head` (the module docstring names why those depend on arrival order)."""
    deliveries = [
        event(at=NOW + timedelta(seconds=1), head_sha=NEXT),
        event(at=NOW + timedelta(seconds=2), head_sha=NEXT, draft=False),
        event(at=NOW + timedelta(seconds=3), head_sha=THIRD, draft=False, labels=["ci"], base="main"),
        event("check_run", head_sha=THIRD, at=NOW + timedelta(seconds=4)),
    ]
    rng = random.Random(1661)
    finals = set()
    for _ in range(50):
        order = deliveries + rng.sample(deliveries, 2)
        rng.shuffle(order)
        current = view()
        for item in order:
            current = fold(current, item).view
        finals.add(replace(current, seen=(), version=0, touched=None, previous_head=None, left=()))
    expected = view(head_sha=THIRD, draft=False, labels=("ci",), base="main", at=NOW + timedelta(seconds=3))
    assert finals == {expected}


def test_a_tie_of_two_heads_keeps_the_view_until_the_reconciliation() -> None:
    """GitHub's `updated_at` counts whole seconds: an event of the same second with another head is no proof."""
    newer = fold(view(), event(at=NOW + timedelta(seconds=1), head_sha=NEXT)).view
    tied = fold(newer, event(at=NOW + timedelta(seconds=1), head_sha=HEAD))
    assert tied.outcome == "tied"
    assert (tied.view.head_sha, tied.view.previous_head, tied.view.tied) == (NEXT, HEAD, True)
    same_state = fold(newer, event(at=NOW + timedelta(seconds=1), head_sha=NEXT))
    assert (same_state.outcome, same_state.view.tied) == ("applied", False)
    snapshot = reconcile(tied.view, replace(newer, head_sha=THIRD, at=NOW + timedelta(seconds=2)))
    assert (snapshot.outcome, snapshot.view.head_sha, snapshot.view.tied) == ("recovered", THIRD, False)
    agreeing = reconcile(tied.view, replace(newer, at=NOW + timedelta(seconds=1), read_at=NOW + timedelta(minutes=1)))
    assert (agreeing.outcome, agreeing.view.tied) == ("in_sync", True), "the tied event's arrival is unknown"
    later = fold(tied.view, event(at=NOW + timedelta(seconds=2), head_sha=NEXT))
    assert (later.outcome, later.view.tied) == ("applied", False)


SECOND = NOW + timedelta(seconds=1)
ARRIVED = NOW + timedelta(seconds=3)


def tied_with_arrivals() -> View:
    """A view of `SECOND` on `NEXT`, tied by an event of the same second on `HEAD` that arrived at `ARRIVED`."""
    first = fold(view(arrived_at=NOW), event(at=SECOND, head_sha=NEXT, received_at=NOW + timedelta(seconds=2))).view
    tied = fold(first, event(at=SECOND, head_sha=HEAD, received_at=ARRIVED))
    assert (tied.outcome, tied.view.arrived_at) == ("tied", ARRIVED)
    return tied.view


def test_an_equal_second_snapshot_read_before_the_last_arrival_neither_overrides_nor_clears_the_tie() -> None:
    tied = tied_with_arrivals()
    early = view(head_sha=HEAD, at=SECOND, read_at=ARRIVED - timedelta(milliseconds=1))
    folded = reconcile(tied, early)
    assert (folded.outcome, folded.view.head_sha, folded.view.tied) == ("tied", NEXT, True)
    agreeing = reconcile(tied, view(head_sha=NEXT, at=SECOND, read_at=ARRIVED, conflict=True))
    assert (agreeing.outcome, agreeing.view.tied, agreeing.view.conflict) == ("in_sync", True, True)
    unknown = reconcile(tied, view(head_sha=HEAD, at=SECOND))
    assert (unknown.outcome, unknown.view.head_sha, unknown.view.tied) == ("tied", NEXT, True)


def test_an_equal_second_snapshot_read_after_the_last_arrival_decides() -> None:
    tied = tied_with_arrivals()
    read = ARRIVED + timedelta(milliseconds=1)
    folded = reconcile(tied, view(head_sha=HEAD, at=SECOND, read_at=read))
    assert (folded.outcome, folded.view.head_sha, folded.view.tied) == ("recovered", HEAD, False)
    assert (folded.view.previous_head, folded.view.arrived_at) == (NEXT, read)
    agreeing = reconcile(tied, view(head_sha=NEXT, at=SECOND, read_at=read))
    assert (agreeing.outcome, agreeing.view.tied, agreeing.view.arrived_at) == ("in_sync", False, read)


def test_an_equal_second_snapshot_that_differs_from_an_untied_view_ties_it_until_a_later_read() -> None:
    current = fold(view(arrived_at=NOW), event(at=SECOND, draft=False, received_at=ARRIVED)).view
    stale_read = reconcile(current, view(at=SECOND, draft=True, read_at=NOW + timedelta(seconds=2)))
    assert (stale_read.outcome, stale_read.view.draft, stale_read.view.tied) == ("tied", False, True)
    fresh = reconcile(stale_read.view, view(at=SECOND, draft=False, read_at=ARRIVED + timedelta(seconds=1)))
    assert (fresh.outcome, fresh.view.tied) == ("in_sync", False)


def test_an_unknown_arrival_makes_the_view_arrival_unknown() -> None:
    known = fold(view(arrived_at=NOW), event(at=SECOND, draft=False, received_at=ARRIVED)).view
    assert known.arrived_at == ARRIVED
    unknown = fold(known, event(at=SECOND + timedelta(seconds=1), draft=True)).view
    assert unknown.arrived_at is None
    assert reconcile(None, view(read_at=ARRIVED)).view.arrived_at == ARRIVED
    newer = reconcile(unknown, view(at=SECOND + timedelta(seconds=5), read_at=ARRIVED + timedelta(seconds=9)))
    assert newer.view.arrived_at == ARRIVED + timedelta(seconds=9)


def test_a_newer_event_heals_an_unknown_arrival() -> None:
    """An event of a later second takes its own receipt; one of the view's second keeps the later known one."""
    unknown = view(arrived_at=None)
    healed = fold(unknown, event(at=SECOND, draft=False, received_at=ARRIVED))
    assert (healed.outcome, healed.view.arrived_at) == ("applied", ARRIVED)
    earlier = fold(view(arrived_at=ARRIVED), event(at=SECOND, draft=False, received_at=NOW))
    assert earlier.view.arrived_at == NOW, "a later second's receipt replaces the view's arrival"
    same_second = fold(healed.view, event(at=SECOND, draft=False, received_at=NOW))
    assert same_second.view.arrived_at == ARRIVED
    still_unknown = fold(unknown, event(at=NOW, draft=False, received_at=ARRIVED))
    assert (still_unknown.outcome, still_unknown.view.arrived_at) == ("tied", None)
    decided = reconcile(healed.view, view(at=SECOND, draft=True, read_at=ARRIVED + timedelta(seconds=1)))
    assert (decided.outcome, decided.view.draft) == ("recovered", True)


def test_an_early_equal_second_snapshot_takes_only_the_conflict() -> None:
    """Read before the newest arrival: an agreeing snapshot is `in_sync` with its conflict, a differing one ties."""
    current = fold(view(arrived_at=NOW), event(at=SECOND, draft=False, received_at=ARRIVED)).view
    early = ARRIVED - timedelta(seconds=1)
    agreeing = reconcile(current, view(at=SECOND, draft=False, read_at=early, conflict=True))
    assert (agreeing.outcome, agreeing.view.conflict, agreeing.view.tied) == ("in_sync", True, False)
    assert replace(agreeing.view, conflict=False) == current
    differing = reconcile(current, view(at=SECOND, draft=True, read_at=early, conflict=True))
    assert (differing.outcome, differing.view.draft, differing.view.conflict) == ("tied", False, False)


def test_left_counts_every_head_the_view_left() -> None:
    moved = fold(view(), event(at=SECOND, head_sha=NEXT)).view
    back = fold(moved, event(at=SECOND + timedelta(seconds=1), head_sha=HEAD)).view
    assert back.left == (HEAD, NEXT)
    same = fold(back, event(at=SECOND + timedelta(seconds=2), head_sha=HEAD, draft=False)).view
    assert same.left == (HEAD, NEXT)
    repaired = reconcile(same, view(head_sha=THIRD, at=SECOND + timedelta(seconds=9)))
    assert (repaired.outcome, repaired.view.left) == ("recovered", (HEAD, NEXT, HEAD))
    long = view(left=tuple(f"{index:040x}" for index in range(events.LEFT_LIMIT)))
    assert len(fold(long, event(at=SECOND, head_sha=NEXT)).view.left) == events.LEFT_LIMIT


def test_labels_are_compared_as_a_set() -> None:
    current = view(labels=("ci", "bug"), arrived_at=NOW)
    reordered = fold(current, event(labels=["bug", "ci"]))
    assert (reordered.outcome, reordered.view.tied) == ("applied", False)
    snapshot = reconcile(current, view(labels=("bug", "ci"), read_at=NOW - timedelta(seconds=1)))
    assert (snapshot.outcome, snapshot.view.tied) == ("in_sync", False)
    other = fold(current, event(labels=["bug"]))
    assert (other.outcome, other.view.tied) == ("tied", True)


def test_a_reopen_starts_a_new_cycle() -> None:
    closed = fold(view(), event(at=SECOND, state="closed")).view
    assert closed.cycle == 0
    reopened = fold(closed, event(at=SECOND + timedelta(seconds=1), state="open")).view
    assert reopened.cycle == 1
    again = fold(reopened, event(at=SECOND + timedelta(seconds=2), state="open", draft=False)).view
    assert again.cycle == 1
    recovered = reconcile(closed, view(at=SECOND + timedelta(seconds=9), state="open"))
    assert (recovered.outcome, recovered.view.cycle) == ("recovered", 1)
    merged = reconcile(reopened, view(at=SECOND + timedelta(seconds=9), state="merged"))
    assert merged.view.cycle == 1


def test_two_events_of_one_second_on_the_same_head_never_act_on_a_guess() -> None:
    """Draft true and draft false in the same second: whichever comes first, the view ends `tied`."""
    second = NOW + timedelta(seconds=1)
    for order in ((True, False), (False, True)):
        current = view()
        for draft in order:
            current = fold(current, event(at=second, draft=draft)).view
        assert current.tied, order


def test_an_event_that_moves_the_head_or_the_base_clears_the_conflict() -> None:
    moved = fold(view(conflict=True), event(at=NOW + timedelta(seconds=1), head_sha=NEXT)).view
    rebased = fold(view(conflict=True), event(at=NOW + timedelta(seconds=1), base="main")).view
    kept = fold(view(conflict=True), event(at=NOW + timedelta(seconds=1), labels=["x"])).view
    assert (moved.conflict, rebased.conflict, kept.conflict) == (False, False, True)


def test_a_snapshot_carries_the_conflict_of_the_head() -> None:
    repaired = reconcile(view(), view(conflict=True, at=NOW + timedelta(seconds=5)))
    assert (repaired.outcome, repaired.view.conflict) == ("in_sync", True)


@pytest.mark.parametrize("missing", ["state", "draft", "base", "head_ref", "fork", "labels"])
def test_a_pull_request_event_carries_its_whole_state(missing: str) -> None:
    fields = {"delivery": "p", "kind": "pull_request", "repo": REPO, "number": 7, "at": NOW, **PULL}
    del fields[missing]
    with pytest.raises(OutOfForm) as refused:
        parse(fields, now=NOW)
    assert refused.value.field == missing


def test_a_newer_snapshot_recovers_lost_events() -> None:
    snapshot = view(head_sha=NEXT, draft=False, at=NOW + timedelta(minutes=1))
    folded = reconcile(view(seen=("d-1",)), snapshot)
    assert folded.outcome == "recovered"
    assert folded.view.head_sha == NEXT
    assert folded.view.previous_head == HEAD
    assert folded.view.seen == ("d-1",)


def test_an_older_snapshot_does_not_undo_an_event() -> None:
    current = fold(view(), event(at=NOW + timedelta(seconds=30), head_sha=NEXT)).view
    folded = reconcile(current, view(at=NOW + timedelta(seconds=10)))
    assert folded.outcome == "ahead"
    assert folded.view == current


def test_an_equal_snapshot_is_in_sync() -> None:
    folded = reconcile(view(), view(at=NOW + timedelta(seconds=5)))
    assert folded.outcome == "in_sync"
    assert folded.view.at == NOW + timedelta(seconds=5)


def test_a_first_snapshot_starts_the_view() -> None:
    assert reconcile(None, view()).outcome == "recovered"


def test_a_foreign_snapshot_is_refused() -> None:
    assert reconcile(view(), view(number=9, at=NOW + timedelta(hours=1))).outcome == "foreign"


GOOD: dict[str, Any] = {
    "delivery": "abc-1",
    "kind": "pull_request",
    "repo": REPO,
    "number": 7,
    "at": NOW,
    **PULL,
}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"delivery": "x" * 81}, "delivery"),
        ({"delivery": "a b"}, "delivery"),
        ({"delivery": None}, "delivery"),
        ({"kind": "member"}, "kind"),
        ({"repo": "Invented-Org/x"}, "repo"),
        ({"repo": "a/b/c"}, "repo"),
        ({"repo": "../etc"}, "repo"),
        ({"number": 0}, "number"),
        ({"number": 2**31}, "number"),
        ({"number": True}, "number"),
        ({"number": "7"}, "number"),
        ({"at": datetime(2026, 12, 18, 12, 0)}, "at"),
        ({"at": NOW + timedelta(minutes=6)}, "at"),
        ({"at": "2026-12-18T12:00:00Z"}, "at"),
        ({"received_at": datetime(2026, 12, 18, 12, 0)}, "received_at"),
        ({"received_at": NOW + timedelta(minutes=6)}, "received_at"),
        ({"received_at": "2026-12-18T12:00:00Z"}, "received_at"),
        ({"head_sha": "A" * 40}, "head_sha"),
        ({"head_sha": None}, "head_sha"),
        ({"head_sha": "a" * 39}, "head_sha"),
        ({"state": "deleted"}, "state"),
        ({"draft": "yes"}, "draft"),
        ({"fork": 1}, "fork"),
        ({"labels": "ci"}, "labels"),
        ({"labels": ["x" * 51]}, "labels"),
        ({"labels": [""]}, "labels"),
        ({"labels": ["l"] * 101}, "labels"),
        ({"labels": [1]}, "labels"),
        ({"base": "dev elop"}, "base"),
        ({"head_ref": "x" * 256}, "head_ref"),
    ],
)
def test_hostile_fields_refuse_the_event(change: dict[str, Any], code: str) -> None:
    with pytest.raises(OutOfForm) as refused:
        parse({**GOOD, **change}, now=NOW)
    assert refused.value.field == code


def test_a_check_needs_no_head() -> None:
    parsed = parse({"delivery": "c", "kind": "check_run", "repo": REPO, "number": 7, "at": NOW}, now=NOW)
    assert parsed.head_sha is None
    assert parse(GOOD, now=NOW).head_sha == HEAD
    assert parse({**GOOD, "received_at": NOW}, now=NOW).received_at == NOW
