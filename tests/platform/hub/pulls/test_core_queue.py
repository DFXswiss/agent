"""The dirty queue of the pull reader (ADR-1137 section 3, `agent_hub.pulls.queue`)."""

from __future__ import annotations

import threading
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.pulls import queue
from agent_hub.pulls.queue import DirtyQueue, Item, Key

REPO = UUID("01a2742e-0000-7000-8000-000000000001")


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def dirty(clock: Clock) -> DirtyQueue:
    return DirtyQueue(bound=3, min_interval=3.0, clock=clock)


def test_keys_name_a_repository_a_pull_request_or_a_branch() -> None:
    assert Key.repo(REPO) == Key("repo", REPO)
    assert Key.pull(REPO, 7).number == 7
    assert Key.branch_of(REPO, "develop").branch == "develop"
    bad: list[tuple[Any, int, str]] = [
        ("pull", 0, ""),
        ("pull", 1, "x"),
        ("branch", 0, ""),
        ("branch", 1, "x"),
        ("repo", 1, ""),
        ("repo", 0, "x"),
        (cast(Any, "tag"), 0, ""),
    ]
    for kind, number, branch in bad:
        with pytest.raises(ValueError, match="key"):
            Key(kind, REPO, number=number, branch=branch)


def test_the_settings_and_the_arguments_are_checked(clock: Clock, dirty: DirtyQueue) -> None:
    with pytest.raises(ValueError, match="bound"):
        DirtyQueue(bound=0, clock=clock)
    with pytest.raises(ValueError, match="bound"):
        DirtyQueue(min_interval=-1, clock=clock)
    with pytest.raises(ValueError, match="unknown reason"):
        dirty.enqueue(Key.repo(REPO), "anything")
    with pytest.raises(ValueError, match="delay"):
        dirty.enqueue(Key.repo(REPO), "issues", delay=-1)
    with pytest.raises(ValueError, match="limit"):
        dirty.take(0)
    with pytest.raises(KeyError):
        dirty.done(Key.repo(REPO))


def test_enqueues_of_one_key_are_coalesced_with_every_reason(dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 1)
    assert dirty.next_due() is None
    assert dirty.enqueue(key, "pull_request")
    assert dirty.enqueue(key, "check")
    assert dirty.stats() == {"waiting": 1, "reading": 0, "dropped": 0}
    assert dirty.next_due() == 0.0
    assert dirty.take() == [Item(key, frozenset({"pull_request", "check"}))]
    assert dirty.stats() == {"waiting": 0, "reading": 1, "dropped": 0}
    assert dirty.done(key) is False
    assert dirty.take() == []


def test_a_key_is_read_at_most_once_per_interval(clock: Clock, dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 2)
    dirty.enqueue(key, "comment")
    [_] = dirty.take()
    dirty.done(key)
    dirty.enqueue(key, "comment")
    assert dirty.take() == []
    assert dirty.next_due() == 3.0
    clock.now += 3.0
    assert dirty.take() == [Item(key, frozenset({"comment"}))]


def test_a_key_marked_dirty_during_its_read_is_read_once_more_after_it(clock: Clock, dirty: DirtyQueue) -> None:
    key = Key.branch_of(REPO, "develop")
    dirty.enqueue(key, "push")
    [_] = dirty.take()
    assert dirty.enqueue(key, "check")
    assert dirty.enqueue(key, "push")
    assert dirty.take() == []  # not twice at once
    assert dirty.done(key) is True
    assert dirty.take() == []  # the interval holds
    clock.now += 3.0
    assert dirty.take() == [Item(key, frozenset({"check", "push"}))]


def test_a_retry_enqueued_during_its_read_keeps_its_delay(clock: Clock, dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 5)
    dirty.enqueue(key, "pull_request")
    [_] = dirty.take()
    dirty.enqueue(key, "mergeable", delay=8.0)  # the merge state's next try, before done()
    assert dirty.done(key) is True
    clock.now += 3.0
    assert dirty.take() == []  # not after the interval: after the delay
    assert dirty.next_due() == 5.0
    clock.now += 5.0
    assert dirty.take() == [Item(key, frozenset({"mergeable"}))]


def test_an_immediate_enqueue_during_a_read_wins_over_a_delayed_one(clock: Clock, dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 6)
    dirty.enqueue(key, "pull_request")
    [_] = dirty.take()
    dirty.enqueue(key, "mergeable", delay=8.0)
    dirty.enqueue(key, "check")
    dirty.done(key)
    clock.now += 3.0
    assert dirty.take() == [Item(key, frozenset({"mergeable", "check"}))]


def test_a_delay_makes_a_key_due_later_and_an_earlier_enqueue_wins(clock: Clock, dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 3)
    dirty.enqueue(key, "mergeable", delay=8.0)
    assert dirty.take() == []
    assert dirty.next_due() == 8.0
    dirty.enqueue(key, "check")
    assert dirty.take() == [Item(key, frozenset({"mergeable", "check"}))]


def test_an_item_says_from_when_on_a_read_answers_its_reasons(clock: Clock, dirty: DirtyQueue) -> None:
    """The newest enqueue counts, also one that came during the read, not its delay (ADR-4716); only the merge state
    waits for the end of its delay, which gives GitHub time to compute."""
    key, late = Key.pull(REPO, 1), Key.pull(REPO, 2)
    dirty.enqueue(key, "check", delay=2.0)
    clock.now += 1.0
    dirty.enqueue(key, "comment")
    dirty.enqueue(late, "reconcile", delay=2.0)
    clock.now += 2.0
    first, second = dirty.take()
    assert (dirty.age(first), dirty.age(second)) == (2.0, 2.0)
    dirty.enqueue(key, "mergeable", delay=8.0)
    dirty.done(key)
    assert dirty.take() == []
    clock.now += 8.0
    [again] = dirty.take()
    assert dirty.age(again) == 0.0


def test_a_key_given_back_unread_comes_with_the_next_take_and_keeps_what_it_asks(
    clock: Clock, dirty: DirtyQueue
) -> None:
    """No interval holds it, since nothing was read; the age of its newest reason stays."""
    key = Key.pull(REPO, 1)
    with pytest.raises(KeyError):
        dirty.defer(Item(key, frozenset({"reconcile"})))
    dirty.enqueue(key, "reconcile")
    clock.now += 1.0
    [item] = dirty.take()
    assert dirty.defer(item) is True
    assert dirty.stats() == {"waiting": 1, "reading": 0, "dropped": 0}
    [again] = dirty.take()
    assert (again, dirty.age(again)) == (item, 1.0)
    clock.now += 1.0
    dirty.enqueue(key, "check", delay=30.0)  # an event that came meanwhile
    dirty.defer(again)
    [both] = dirty.take()
    assert both.reasons == {"reconcile", "check"}
    assert dirty.age(both) == 0.0


def test_take_hands_the_earliest_first_up_to_the_limit(clock: Clock, dirty: DirtyQueue) -> None:
    first, second, third = Key.pull(REPO, 1), Key.pull(REPO, 2), Key.repo(REPO)
    dirty.enqueue(third, "issues", delay=1.0)
    dirty.enqueue(second, "reconcile")
    dirty.enqueue(first, "reconcile")
    clock.now += 1.0
    assert [item.key for item in dirty.take(2)] == [second, first]
    assert [item.key for item in dirty.take(2)] == [third]


def test_the_queue_is_bounded_and_counts_what_it_refused(dirty: DirtyQueue) -> None:
    for number in (1, 2, 3):
        assert dirty.enqueue(Key.pull(REPO, number), "reconcile")
    assert dirty.enqueue(Key.pull(REPO, 4), "reconcile") is False
    assert dirty.enqueue(Key.pull(REPO, 1), "check")  # a known key is always coalesced
    assert dirty.stats() == {"waiting": 3, "reading": 0, "dropped": 1}


def test_a_read_that_returns_into_a_full_queue_is_refused(dirty: DirtyQueue) -> None:
    key = Key.pull(REPO, 9)
    dirty.enqueue(key, "check")
    [_] = dirty.take()
    dirty.enqueue(key, "check")
    for number in (1, 2, 3):
        dirty.enqueue(Key.pull(REPO, number), "reconcile")
    assert dirty.done(key) is False
    assert dirty.stats()["dropped"] == 1


def test_wait_returns_when_a_key_is_due_or_the_time_is_up(clock: Clock, dirty: DirtyQueue) -> None:
    assert dirty.wait(0) is False
    dirty.enqueue(Key.repo(REPO), "issues")
    assert dirty.wait(5) is True


def test_wait_sleeps_until_the_due_time_of_a_delayed_key() -> None:
    dirty = DirtyQueue(min_interval=0)
    dirty.enqueue(Key.repo(REPO), "issues", delay=0.05)
    assert dirty.wait(0.01) is False
    assert dirty.wait(5) is True


def test_wait_wakes_on_an_enqueue_of_another_thread() -> None:
    dirty = DirtyQueue()
    woke: list[bool] = []
    reader = threading.Thread(target=lambda: woke.append(dirty.wait(5)))
    reader.start()
    dirty.enqueue(Key.repo(REPO), "issues")
    reader.join(5)
    assert woke == [True]


def test_the_process_has_one_shared_queue() -> None:
    assert isinstance(queue.QUEUE, DirtyQueue)
    assert queue.QUEUE.bound == queue.DEFAULT_BOUND
    assert queue.QUEUE.min_interval == queue.DEFAULT_MIN_INTERVAL
