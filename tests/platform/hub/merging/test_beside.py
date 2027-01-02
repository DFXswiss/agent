"""U-HUB-merging (ADR-1660 section 4): the merge executor carries the bases of a pass beside each other
(`agent_hub.merging.beside`), so a merge GitHub answers slowly holds up no request of another base, while the merges into
one base stay one after the other.

Red before: `executor.run_pass` carried one base after the other on the thread of the job."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest

from agent_hub.http import timing
from agent_hub.jobs import wake
from agent_hub.merging import beside, policy
from agent_hub.merging.basewait import EXECUTE_JOB
from agent_hub.merging.policy import Pinned, Written
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer, ask, grant, pull
from tests.platform.hub.merging.test_executor import run, state

PATIENT = 20.0
"""How long a test waits for what another thread does; only a red test waits that long."""
ORG = UUID(int=1)
SLOW, QUICK, LATE = (ORG, "o/slow", "develop"), (ORG, "o/quick", "develop"), (ORG, "o/late", "develop")


def asked_on(checkpoints: Checkpoints, number: int, base: str) -> str:
    """A queued request of the writer for pull request `number` into `base`; its ID."""
    person = checkpoints.scene.writer
    grants = "SELECT 1 FROM hub.merge_grant WHERE person_id = %s AND base = %s"
    if not checkpoints.outbox.desk.rows(grants, person.id, base):
        assert grant(checkpoints, person.id, base=base)[0] == 200
    pull(checkpoints, number, base=base)
    status, body = ask(checkpoints, person, number, base=base)
    assert status == 200, body
    return str(body["id"])


@dataclass
class Slow(Writer):
    """A writer whose write of the request `slow` ends only once the request `quick` was written, which it notes."""

    slow: str = ""
    quick: str = ""
    written: threading.Event = field(default_factory=threading.Event)
    beside: bool = False

    def merge(self, request: Pinned, method: str) -> Written:
        if request.id == self.slow:
            self.beside = self.written.wait(PATIENT)
        answer = super().merge(request, method)
        if request.id == self.quick:
            self.written.set()
        return answer


def test_a_slow_merge_does_not_delay_one_of_another_base(checkpoints: Checkpoints) -> None:
    """The older request's merge waits at GitHub; the one of the other base is merged meanwhile, in the same pass."""
    engine = Engine()
    policy.configure(assessor=engine)
    slow, quick = asked_on(checkpoints, 801, "rel-slow"), asked_on(checkpoints, 802, "rel-quick")
    writer = Slow(slow=slow, quick=quick)
    assert run(checkpoints, engine, writer) == 2
    assert writer.beside
    assert [call[0] for call in writer.calls] == [quick, slow]
    assert [state(checkpoints, ident) for ident in (slow, quick)] == [("merged", None, 0, "c" * 40)] * 2


def test_merges_into_one_base_stay_one_after_the_other(checkpoints: Checkpoints) -> None:
    """Two requests of one base and one of another: no two writes into one base are under way at once, and every one is
    merged exactly once."""
    engine = Engine()
    policy.configure(assessor=engine)
    bases = {asked_on(checkpoints, 811 + index, base): base for index, base in enumerate(["rel-a", "rel-a", "rel-b"])}
    under_way: list[str] = []
    together: list[str] = []
    lock = threading.Lock()

    @dataclass
    class Watched(Writer):
        def merge(self, request: Pinned, method: str) -> Written:
            with lock:
                together.extend(base for base in under_way if base == request.base)
                under_way.append(request.base)
            answer = super().merge(request, method)
            with lock:
                under_way.remove(request.base)
            return answer

    writer = Watched()
    for _ in range(3):
        run(checkpoints, engine, writer)
    assert together == []
    assert sorted(call[0] for call in writer.calls) == sorted(bases)
    assert {state(checkpoints, ident)[0] for ident in bases} == {"merged"}


def test_a_base_that_is_woken_while_a_pass_runs_is_carried_in_it() -> None:
    """A request queued while another base is under way does not wait for it, nor does a further request of a base that
    was under way itself when the pass read the due bases again."""
    queue, carried = [SLOW, QUICK], list[Any]()
    done = threading.Event()
    lock = threading.Lock()

    def due() -> list[beside.Base]:
        with lock:
            found = list(queue)
            queue.clear()
        return found

    def one(base: beside.Base) -> int:
        carried.append(base)
        if base == SLOW:
            assert done.wait(PATIENT)
        elif base == QUICK:
            with lock:
                queue.append(LATE)
            wake(EXECUTE_JOB)
        else:
            done.set()
        return 1

    assert beside.carry(due, one) == 3
    assert carried[-1] == LATE


def test_a_further_request_of_a_base_under_way_follows_it_in_the_same_pass() -> None:
    """The read after a wake leaves out a base under way; its end has the pass read once more, while another one runs."""
    reads, carried = list[int](), list[Any]()
    read_again, done = threading.Event(), threading.Event()

    def due() -> list[beside.Base]:
        reads.append(len(carried))
        if len(reads) == 2:
            read_again.set()  # the base `QUICK` is under way: the database leaves it out
        return {1: [SLOW, QUICK], 3: [QUICK]}.get(len(reads), [])

    def one(base: beside.Base) -> int:
        carried.append(base)
        if base == SLOW:
            assert done.wait(PATIENT)
        elif carried.count(QUICK) == 1:
            wake(EXECUTE_JOB)
            assert read_again.wait(PATIENT)
        else:
            done.set()
        return 1

    assert beside.carry(due, one) == 3
    assert (len(reads), carried.count(QUICK)) == (3, 2)


def test_a_pass_takes_no_more_bases_after_its_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(beside, "PASS_SECONDS", 0.0)
    monkeypatch.setattr(beside, "LOOK_SECONDS", 0.01)
    reads: list[None] = []
    ended = threading.Event()

    def due() -> list[beside.Base]:
        reads.append(None)
        return [SLOW]

    def one(_base: beside.Base) -> int:
        wake(EXECUTE_JOB)
        ended.wait(0.1)  # several looks long
        return 1

    assert (beside.carry(due, one), len(reads)) == (1, 1)


def test_at_most_the_fixed_number_of_bases_is_carried_at_once_as_the_job() -> None:
    """Ten due bases: `WORKERS` at once and never more, each with the job as the owner of its statements
    (`timing.attributed`)."""
    bases = [(ORG, f"o/r{index}", "develop") for index in range(10)]
    full = threading.Barrier(beside.WORKERS)
    now, most, order, owners = 0, 0, list[Any](), list[Any]()
    lock = threading.Lock()

    def one(base: beside.Base) -> int:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
            order.append(base)
            owners.append(timing.CURRENT.get())
        if base in bases[: beside.WORKERS]:
            full.wait(PATIENT)  # all of them at the same time
        with lock:
            now -= 1
        return 1

    with timing.attributed(EXECUTE_JOB) as owner:
        assert beside.carry(lambda: bases, one) == 10
    assert most == beside.WORKERS
    assert all(found is owner for found in owners)
    assert sorted(order) == sorted(bases)


def test_an_error_of_one_base_ends_the_pass_after_the_others() -> None:
    """As before, an error no request explains (the database) ends the pass; what is under way ends first."""
    other = threading.Event()
    begun: list[Any] = []

    def one(base: beside.Base) -> int:
        begun.append(base)
        if base == QUICK:
            raise LookupError("no connection")
        if base == SLOW:
            other.wait(0.1)
            other.set()
        return 1

    more = [(ORG, f"o/r{index}", "develop") for index in range(10)]
    with pytest.raises(LookupError):
        beside.carry(lambda: [SLOW, QUICK, *more], one)
    assert other.is_set()
    assert len(begun) < 12
    assert beside.carry(lambda: [], one) == 0
