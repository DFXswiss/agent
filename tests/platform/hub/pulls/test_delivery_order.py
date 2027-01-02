"""The orders of deliveries and reads of one pull request that ADR-1153 lists ("Only the pull request it was given to"),
each on a real PostgreSQL with GitHub as a double: what the row holds after it, and what is logged as lost."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.pulls import handoff, reader, reconciler
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.queue import Key
from tests.platform.hub.pulls.github_double import FakePull, FakeRepo, comment
from tests.platform.hub.pulls.test_pull_reader import NAME, entries, frames, key, pool, pull_payload, scene
from tests.platform.hub.pulls.test_reconciler import Two, lost, two

__all__ = ["entries", "frames", "key", "pool", "scene", "two"]  # the neighbours' fixtures

A, B, NONE = ("PR_node11", 900011), ("PR_replaced", 99), (None, None)


class Orders:
    """Pull request `number` at GitHub, which answers the IDs `present`, and the two readers of the hub. Each entry of
    `during` happens once GitHub computed an answer on it and before the hub has that answer."""

    def __init__(self, two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
        self.two, self.scene, self.number, self.seq = two, two.scene, 11, 0
        self.present = A
        self.during: list[Callable[[], object]] = []
        answer = self.scene.github._pull

        def named(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
            found = answer(repo, variables)
            if found is not None and variables["number"] == self.number:
                found["pullRequest"] |= {"id": self.present[0], "fullDatabaseId": str(self.present[1])}
                if self.during:
                    self.during.pop(0)()
            return found

        monkeypatch.setattr(self.scene.github, "_pull", named)
        for _ in range(5):
            two.both()
        assert self.ids() == A
        self.repo = self.scene.repo()
        self.pull = self.scene.github.repos[NAME].pulls[11]

    def ids(self) -> tuple[Any, Any]:
        found = self.scene.pull(self.number, "node_id, github_id")
        return found[0], found[1]

    def deliver(
        self, of: tuple[str | None, int | None], *, at: datetime | None = None, queued: bool = False, updated: str = ""
    ) -> None:
        """The relay hands on a delivery of the pull request `of` with the time `at` it took (default now); `queued`:
        the read it asks for reaches the queue of the hub's reader."""
        self.seq += 1
        payload = pull_payload(
            id=of[1], node_id=of[0], number=self.number, updated_at=updated or "2026-11-21T11:00:00Z"
        )
        with self.scene.writer.transaction():
            at = at or self.scene.clock()
            handed = handoff.hand_off_safely(self.scene.writer, "pull_request", payload, self.seq, at)
        assert isinstance(handed, handoff.Reads)
        if queued:
            self.scene.queue.enqueue(Key.pull(self.repo.id, self.number), "pull_request")

    def read(self, by: reader.Reader, *, earlier: float = 0) -> bool:
        """An event's read of the reader `by`, whose process has a clock `earlier` by so many seconds."""
        clock = self.scene.clock
        behind = timedelta(seconds=earlier)
        context = SimpleNamespace(**{**vars(self.scene.context), "clock": lambda: clock() - behind})
        return by.loop.run_until_complete(by.read_pull(context, self.repo, self.number, False))

    def taken_since(self, seconds: int) -> None:
        """The delivery took the IDs so many seconds earlier than it did."""
        self.scene.writer.execute(
            "UPDATE hub.core_pull SET unidentified_since = unidentified_since - make_interval(secs => %s)", (seconds,)
        )

    def reconcile(self, seconds: float) -> int:
        """A pass of the reconciliation's job after `seconds`; how often it asked GitHub for the pull request."""
        self.scene.clock.advance(seconds)
        count = len(self.scene.github.queries)
        reconciler.reconcile(self.scene.context)
        asked = self.scene.github.queries[count:]
        return sum(operation == "pull" and values["number"] == self.number for operation, values in asked)

    def end(self) -> None:
        """The pull request is closed at GitHub, and the hub has read it since."""
        self.pull.state, self.pull.updated = "CLOSED", "2026-11-21T11:40:00Z"
        self.pull.closed_at = self.pull.updated
        assert self.read(self.scene.reader) is True
        assert (self.ids(), self.scene.pull(self.number, "state")) == (A, ("closed",))

    def check_ends_now(self) -> None:
        self.pull.contexts[0]["completedAt"] = self.scene.clock().strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def orders(two: Two, monkeypatch: pytest.MonkeyPatch) -> Orders:
    return Orders(two, monkeypatch)


@pytest.mark.parametrize(
    "case",
    ["before_the_answer", "with_the_relay_s_earlier_time", "of_the_same_pull_request", "that_makes_the_row"],
)
def test_a_read_writes_nothing_after_a_delivery(orders: Orders, case: str) -> None:
    """The read began before the delivery was written, in the same instant or later than the time the relay took for it,
    so no time tells the two apart. Its answer names the pull request from before."""
    scene, taken = orders.scene, orders.scene.clock()
    if case == "with_the_relay_s_earlier_time":
        orders.deliver(B)
        assert orders.ids() == NONE
        scene.clock.advance(5)
    if case == "that_makes_the_row":
        orders.number = 14
        scene.github.repos[NAME].pulls[14] = FakePull(14, "14" * 20)
    of = A if case == "of_the_same_pull_request" else B
    orders.during.append(lambda: orders.deliver(of, at=taken))
    assert orders.read(scene.reader) is False
    assert orders.during == []
    left = {"of_the_same_pull_request": A, "that_makes_the_row": B}.get(case, NONE)
    assert orders.ids() == left
    assert scene.pull(orders.number, "written_by, delivery_seq") == ("delivery", orders.seq)
    scene.clock.advance(3)  # past the queue's least interval between two reads of a key
    again = [item.reasons for item in scene.queue.take() if item.key == Key.pull(orders.repo.id, orders.number)]
    assert again == [{"pull_request"}], "the refused read was not queued again"


@pytest.mark.parametrize("of", [B, NONE, A], ids=["another", "no_ids", "the_same"])
def test_a_delivery_with_a_field_that_cannot_be_read_takes_the_ids_all_the_same(
    orders: Orders, of: tuple[str | None, int | None]
) -> None:
    """Its time cannot be read, so none of its fields is written; the IDs it names say whose delivery it is. Red before:
    the row kept the IDs it had until the queued read, and a read under way wrote them again."""
    scene, marks = orders.scene, "title, updated_at, read_at, identity_seq"
    before = scene.pull(11, marks)
    orders.during.append(lambda: orders.deliver(of, updated="yesterday", queued=True))
    if of == A:  # it says nothing against the row, so the read under way writes as ever
        orders.pull.comments.append(comment(104, "Written all the same."))
        assert orders.read(scene.reader) is True
        assert (orders.ids(), scene.pull(11, "identity_seq")) == (A, before[3:])
        return
    assert orders.read(scene.reader) is False
    assert (orders.ids(), scene.pull(11, marks)) == (NONE, (*before[:3], before[3] + 1))
    assert scene.pull(11, "written_by, delivery_seq, unidentified_since IS NULL") == ("delivery", orders.seq, False)
    orders.present = B
    scene.run(5)
    assert (orders.ids(), scene.pull(11, "unidentified_since")) == (B, (None,))


def test_a_read_that_began_after_a_delivery_writes_whatever_the_clocks_say(orders: Orders) -> None:
    orders.deliver(B, at=orders.scene.clock() + timedelta(seconds=60))
    orders.present = B
    assert orders.read(orders.scene.reader) is True
    assert (orders.ids(), orders.scene.pull(11, "written_by")) == (B, ("read",))


def test_an_earlier_read_writes_nothing_after_a_delivery_and_a_later_read(orders: Orders) -> None:
    """The later read leaves no mark of the delivery but the number of the row's writes, and runs in a process whose
    clock is behind."""

    def replaced() -> None:
        orders.deliver(B)
        orders.present = B
        beside = threading.Thread(target=lambda: orders.read(orders.two.job, earlier=10))
        beside.start()
        beside.join()
        assert orders.ids() == B

    orders.during.append(replaced)
    assert orders.read(orders.scene.reader) is False
    assert orders.ids() == B
    assert orders.scene.queue.stats()["waiting"] == 1


def test_a_healthy_queued_read_the_reconciliation_beats_logs_nothing(
    orders: Orders, caplog: pytest.LogCaptureFixture
) -> None:
    """GitHub has had the other pull request, with another number of comments, for an hour; the delivery came now."""
    orders.pull.comments.append(comment(104, "Of the other one."))
    orders.scene.clock.advance(59)
    orders.deliver(B, queued=True)
    orders.present = B
    lost(caplog)
    assert orders.reconcile(1) == 1
    assert (orders.ids(), lost(caplog)) == (B, [])
    count = len(orders.scene.github.queries)
    orders.scene.run(0.5)
    assert orders.scene.operations()[count:] == []


def test_after_a_hold_the_queued_reads_have_their_time_again(orders: Orders, caplog: pytest.LogCaptureFixture) -> None:
    """A hold of GitHub keeps every queued read waiting, and the reconciliation is the first one after it."""
    orders.deliver(B, queued=True)
    orders.taken_since(600)
    orders.present, orders.two.job.was_held = B, True
    lost(caplog)
    assert orders.reconcile(60) == 1
    assert (orders.ids(), lost(caplog)) == (B, [])


def test_ids_a_lost_read_did_not_bring_are_logged_once(orders: Orders, caplog: pytest.LogCaptureFixture) -> None:
    """A check that ends in this second says nothing of when the IDs were taken."""
    orders.deliver(B)
    orders.taken_since(40)
    orders.present = B
    lost(caplog)
    orders.scene.clock.advance(60)
    orders.check_ends_now()
    assert orders.reconcile(0) == 1
    [said] = lost(caplog)
    assert f"repo={orders.repo.id} pull=11: the reconciliation read the IDs a delivery took 4" in said
    assert (orders.ids(), orders.scene.pull(11, "unidentified_since")) == (B, (None,))
    assert (orders.reconcile(60), lost(caplog)) == (0, [])


@pytest.mark.parametrize("case", ["both_lost", "second_read_came"])
def test_a_second_delivery_during_the_reconciliation_s_read(
    orders: Orders, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    orders.deliver(B)
    orders.taken_since(40)
    orders.during.append(lambda: orders.deliver(B, queued=case == "second_read_came"))
    lost(caplog)
    assert orders.reconcile(60) == 1
    assert (orders.ids(), lost(caplog)) == (NONE, [])
    orders.present = B
    if case == "second_read_came":
        orders.scene.run()
        assert orders.ids() == B
    assert orders.reconcile(3) == (case == "both_lost")
    assert (orders.ids(), orders.two.job.found, orders.two.job.reconciling) == (B, {}, {})
    assert len(lost(caplog)) == (case == "both_lost")
    assert (orders.reconcile(60), lost(caplog)) == (0, [])


async def _failing(*_args: Any, **_kwargs: Any) -> bool:
    raise GitHubAppError("unavailable")


@pytest.mark.parametrize("case", ["read_lost", "read_failed", "read_came", "read_waits"])
def test_an_ended_pull_request_has_its_ids_read_again(
    orders: Orders, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A delivery of the other pull request, older by GitHub's time, takes the IDs of a closed one, which no list of
    the reconciliation names. Red before: without the queued read no later one brought them, and no release of the pull
    request could be saved any more."""
    orders.end()
    orders.scene.clock.advance(59)
    orders.deliver(B, queued=case != "read_lost")
    assert (orders.ids(), orders.scene.pull(11, "state")) == (NONE, ("closed",))
    orders.present = B
    lost(caplog)
    if case == "read_failed":
        with monkeypatch.context() as patch:
            patch.setattr(orders.scene.reader, "read_pull", _failing)
            orders.scene.run()
        assert (orders.ids(), orders.scene.queue.stats()["waiting"]) == (NONE, 0)
    if case == "read_came":
        orders.scene.run()
        assert orders.ids() == B
    if case != "read_waits":
        orders.taken_since(40)
    assert orders.reconcile(1) == (case != "read_came")
    assert (orders.ids(), orders.scene.pull(11, "state, unidentified_since")) == (B, ("closed", None))
    assert len(lost(caplog)) == (case in {"read_lost", "read_failed"})
    assert (orders.reconcile(60), lost(caplog), orders.two.job.found) == (0, [], {})


@pytest.mark.parametrize("now", ["open", "closed"])
def test_a_waiting_read_is_no_loss_where_the_state_is_another_one(
    orders: Orders, caplog: pytest.LogCaptureFixture, now: str
) -> None:
    """The pull request that replaced a closed one is open, or the other way round: GitHub's list shows a state the hub
    does not hold, and the read queued with the delivery that took the IDs is still to come."""
    if now == "open":
        orders.end()
    orders.scene.clock.advance(59)
    orders.deliver(B, queued=True)
    orders.present = B
    orders.pull.state, orders.pull.closed_at = now.upper(), None if now == "open" else "2026-11-21T11:30:00Z"
    lost(caplog)
    assert orders.reconcile(1) == 1
    assert (orders.ids(), orders.scene.pull(11, "state"), lost(caplog)) == (B, (now,), [])


def test_an_ended_row_from_before_the_ids_is_not_read_for_them(orders: Orders) -> None:
    orders.end()
    orders.scene.writer.execute("UPDATE hub.core_pull SET node_id = NULL, github_id = NULL WHERE number = 11")
    assert (orders.reconcile(60), orders.ids()) == (0, NONE)


@pytest.mark.parametrize("case", ["written", "failed"])
def test_what_was_found_stays_until_the_read_that_writes_it(
    orders: Orders, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The event of a comment is lost. A delivery that says nothing of it comes while the reconciliation reads, and a
    check ends before the next read, whose answer is then of this second."""
    orders.pull.comments.append(comment(104, "Nobody said it."))
    orders.pull.updated = "2026-11-21T11:30:00Z"
    orders.during.append(lambda: orders.deliver(A, updated=orders.pull.updated))
    lost(caplog)
    assert orders.reconcile(60) == 1
    assert (orders.scene.pull(11, "comments, written_by"), lost(caplog)) == ((3, "delivery"), [])
    wait = 3.0
    if case == "failed":
        with monkeypatch.context() as patch:
            patch.setattr(orders.two.job, "read_pull", _failing)
            assert orders.reconcile(3) == 0
        assert lost(caplog) == []
        wait = 60.0
    orders.scene.clock.advance(wait)
    orders.check_ends_now()
    assert orders.reconcile(0) == 1
    assert orders.scene.pull(11, "comments") == (4,)
    assert len(lost(caplog)) == 1
    assert (orders.two.job.found, orders.reconcile(60), lost(caplog)) == ({}, 0, [])
