"""U-HUB-records (ADR-4405, "Every time the row keeps"): what a read said of one head never speaks for another, over
drawn histories of a pull request outside the core repositories on a real PostgreSQL.

A history draws, with a fixed seed, pushes registered early, late and out of order, reads of the hub that show a head or
fail, reads of sessions whose verdicts come early, late or never, and points where the hub before ADR-4405 takes over
and hands back. This hub writes through its own functions and statements, the other one through its statements, word for
word (`PREVIOUS_NOTE`, `PREVIOUS_READ`). After every step:

- the row keeps the head, the time of the newest registration and whether a session's read alone names the head as
  `Told` says, the rules of the decision written down a second time without SQL;
- every time that names no head of its own is the time of a read that showed the very head the row keeps;
- a registration newer than every one before it took the head, unless this hub wrote it and a read `GRACE` after it had
  shown the kept one;
- once such a registration names the kept head, however late, both hubs compare the reviews of the other heads, as the
  hub before ADR-4405 does after every registration;
- `outside.MOVED` and `Held.moves` agree at every time that decides;
- neither a session's move nor a confirmation made a statement of either hub select the row for a read of GitHub.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.pulls import review_carry
from agent_hub.records import outside, outside_read
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_records_outside import REPO
from tests.platform.hub.contexts.test_records_true_head import PREVIOUS_DUE_OUTSIDE, PREVIOUS_NOTE, PREVIOUS_READ
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops

HEADS = ("a" * 40, "b" * 40, "c" * 40)
REVIEWED = ((1, HEADS[0]), (2, HEADS[1]))
"""The run and the head of each clean review the pull request starts with."""
HISTORIES, STEPS = 20, 100
SECOND = timedelta(seconds=1)
Named = tuple[str, datetime]


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@dataclass
class Told:
    """The row as ADR-4405 decides it."""

    head: str
    registered: datetime
    own: datetime | None = None
    """The newest read that named the kept head since the row took it."""
    left: datetime | None = None
    """The newest read that named a head the row has left."""
    facts: Named | None = None
    observed: Named | None = None
    alone: bool = False

    def newest(self) -> datetime:
        hub = [found[1] for found in (self.facts, self.observed) if found is not None]
        return max([self.registered, *(at for at in (self.own, self.left) if at is not None), *hub])

    def proof(self) -> datetime | None:
        """The newest read known to have shown the kept head."""
        hub = [found[1] for found in (self.facts, self.observed) if found is not None and found[0] == self.head]
        return max([*hub, *([] if self.own is None else [self.own])], default=None)

    def moves(self, began: datetime) -> bool:
        return self.registered + outside.GRACE <= began and self.newest() < began

    def take(self, head: str, own: datetime | None) -> None:
        self.left = max((at for at in (self.left, self.own) if at is not None), default=None)
        self.head, self.own = head, own

    def register(self, head: str, at: datetime, *, previous: bool) -> None:
        if at <= self.registered:
            return
        proof = self.proof()
        if head == self.head or previous or proof is None or proof < at + outside.GRACE:
            self.alone = False
            if head != self.head:
                self.take(head, None)
        self.registered = at

    def session(self, head: str, began: datetime) -> None:
        if head == self.head:
            self.own = began if began > self.newest() else self.own
        elif self.moves(began):
            self.take(head, began)
            self.alone = True

    def read(self, head: str | None, began: datetime, now: datetime, *, previous: bool) -> None:
        if head is None:
            if self.facts is not None and (self.observed is None or self.observed[1] < self.facts[1]):
                self.observed = self.facts
            self.facts = None
            return
        if not previous and head == self.head:
            self.own, self.alone = max(began, self.own or began), False
        elif not previous and self.moves(began):
            self.take(head, began)
            self.alone = False
        self.facts = (head, now)


class History:
    """One drawn history of the pull request `number`, reviewed clean at two heads."""

    def __init__(self, ops: Ops, number: int, met: Counter[str]) -> None:
        self.ops, self.number, self.met = ops, number, met
        self.draw = random.Random(number)
        self.task, session = ops.session()
        self.wg = ops.scene.sessions[session][1]
        self.previous, self.true = False, HEADS[0]
        self.pushes: list[Named] = []
        self.verdicts: list[Named] = []
        self.reading: datetime | None = None
        self.named: set[Named] = set()
        now = ops.hub.clock()
        self.told = Told(HEADS[0], now)
        self.note(HEADS[0], now, previous=False)
        [(self.id,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull WHERE number = %s", number)
        for run, head in REVIEWED:
            ops.desk.execute(
                "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id,"
                " at, run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s,"
                " %s, %s, 1, '{model-x}', 0, 0, 0)",
                *(uuid4(), ops.desk.org, self.wg, self.id, number, head, session, self.task, now, run),
            )

    def note(self, head: str, at: datetime, *, previous: bool) -> None:
        now = self.ops.hub.clock()
        place: dict[str, Any] = {"org": self.ops.desk.org, "wg": self.wg, "task": UUID(str(self.task))}
        with self.ops.hub.pool.connection() as connection, connection.transaction():
            if previous:
                values = {**place, "id": uuid4(), "repo": REPO.lower(), "number": self.number}
                connection.execute(PREVIOUS_NOTE, {**values, "head": head, "at": at, "now": now})
            else:
                outside.note(connection, **place, pull=(REPO, self.number), head=head, at=at, now=now, by=uuid4())

    def step(self) -> None:
        self.ops.hub.clock.advance(self.draw.choice((1, 20, 90, 301, 400)))
        if self.draw.random() < 0.35:
            self.previous = not self.previous
            self.met["rollback" if self.previous else "upgrade"] += 1
        actions = (self.push, self.register, self.hub, self.asks, self.gives)
        self.draw.choices(actions, (1, 2, 1, 2, 2))[0]()
        self.check()

    def push(self) -> None:
        """Pushes through the platform end one after the other; their registrations come some steps later, mostly in
        their order."""
        for _ in range(self.draw.randint(2, 4)):
            self.ops.hub.clock.advance(30)
            self.true = self.draw.choice(HEADS)
            self.pushes.append((self.true, self.ops.hub.clock()))
        if self.draw.random() < 0.1:
            self.register()

    def shown(self) -> str:
        """What GitHub shows a read: mostly the newest push, else a head from before it or from outside."""
        return self.true if self.draw.random() < 0.7 else self.draw.choice(HEADS)

    def register(self) -> None:
        if not self.pushes:
            return
        head, at = self.pushes.pop(0 if self.draw.random() < 0.9 else self.draw.randrange(len(self.pushes)))
        before, left = self.told.head, self.told.left
        newer, alone = at > self.told.registered, self.told.alone
        shown = any(kept == before and seen >= at + outside.GRACE for kept, seen in self.named)
        self.told.register(head, at, previous=self.previous)
        self.note(head, at, previous=self.previous)
        if not newer:
            self.met["older registration beside a session's head"] += alone
            return
        kept = self.row()[0]
        if self.previous or not shown:
            assert kept == head, self.where()
        if kept == head:
            due = {run for run, reviewed in REVIEWED if reviewed != head}
            assert self.chosen()[1:] == (due, due), self.where()
        self.met["late registration of a session's head"] += not self.previous and alone and head == before and shown
        self.met["registration a read outweighs"] += kept != head
        self.met["registration a read of a left head does not outweigh"] += (
            not self.previous and kept == head != before and left is not None and left >= at + outside.GRACE
        )

    def hub(self) -> None:
        """The hub's own read begins, or the one under way ends and is written by whichever hub runs then."""
        now = self.ops.hub.clock()
        if self.reading is None:
            self.reading = now
            return
        began, self.reading = self.reading, None
        head = None if self.draw.random() < 0.25 else self.shown()
        before = self.told.head
        self.told.read(head, began, now, previous=self.previous)
        if head is not None:
            self.named |= {(head, began), (head, now)}
        facts = None if head is None else {"head_sha": head}
        row = (self.id, REPO.lower(), self.number, None, None)
        values = outside_read.write_params(row, None if head is None else "open", facts, now, began=began)
        with self.ops.hub.pool.connection() as connection, connection.transaction():
            connection.execute(PREVIOUS_READ if self.previous else outside_read.WRITE, values)
        self.met["failed read"] += head is None
        self.met["head the hub's read moved"] += self.told.head != before

    def asks(self) -> None:
        """A session reads the pull request now; its verdict comes later or never."""
        self.verdicts.append((self.shown(), self.ops.hub.clock()))
        self.named.add(self.verdicts[-1])

    def gives(self) -> None:
        """An accepted verdict names one of the reads; the hub before ADR-4405 knows nothing of it."""
        if not self.verdicts or self.previous:
            return
        head, began = self.verdicts.pop(-1 if self.draw.random() < 0.7 else self.draw.randrange(len(self.verdicts)))
        before, chosen, moves = self.told.head, self.chosen(), self.told.moves(began)
        newer = began > self.told.newest()
        self.told.session(head, began)
        with self.ops.hub.pool.connection() as connection, connection.transaction():
            if head == before:
                outside.confirm(connection, self.id, head, began=began)
            else:
                assert outside.seen(connection, self.id, head, began=began) == moves, self.where()
        for after, earlier in zip(self.chosen(), chosen, strict=True):
            assert after <= earlier, self.where()
        self.met["head a session's read confirmed"] += head == before and newer
        self.met["head a session's read moved"] += head != before and moves

    def chosen(self) -> tuple[set[Any], set[Any], set[Any]]:
        """What the two hubs would read of GitHub for this pull request now: the scheduled read, which both choose
        alike, and the runs whose review this hub and the one before compares."""
        now, org = self.ops.hub.clock(), self.ops.desk.org
        busy = now - timedelta(seconds=outside_read.READ_SECONDS)
        window = {"org": org, "since": now - review_carry.OUTSIDE_WINDOW, "limit": 200}
        scheduled = {"org": org, "now": now, "busy": busy, "recent": busy, "limit": 200}
        with self.ops.hub.pool.connection() as connection:
            due = connection.execute(outside_read.DUE, scheduled).fetchall()
            ours = review_carry.due_outside(connection, UUID(str(org)), now)
            theirs = connection.execute(PREVIOUS_DUE_OUTSIDE, window).fetchall()
        return (
            {row[2] for row in due if row[2] == self.number},
            {item.run for item in ours if item.number == self.number},
            {row[6] for row in theirs if row[3] == self.number},
        )

    def row(self) -> tuple[Any, ...]:
        found: list[tuple[Any, ...]] = self.ops.desk.rows(
            "SELECT head_sha, COALESCE(registered_at, head_at), registered_at IS NOT NULL, head_observed,"
            " head_observed_at, head_read_at, head_seen_at, head_confirmed_at, head_moved_at"
            " FROM hub.pull_record_pull WHERE id = %s",
            self.id,
        )
        return found[0]

    def check(self) -> None:
        head, registered, alone, observed, observed_at, *own = self.row()
        assert (head, registered, alone) == (self.told.head, self.told.registered, self.told.alone), self.where()
        assert all((head, at) in self.named for at in own if at is not None), self.where()
        assert observed is None or (observed, observed_at) in self.named, self.where()
        if alone:
            assert self.chosen()[1:] == (set(), set()), self.where()
        other = next(sha for sha in HEADS if sha != head)
        with self.ops.hub.pool.connection() as connection, connection.transaction():
            held = outside.held(connection, UUID(str(self.ops.desk.org)), REPO, self.number)
            assert held is not None
            assert held.newest == self.told.newest(), self.where()
            for at in (held.newest, registered + outside.GRACE):
                for began in (at - SECOND, at, at + SECOND):
                    asked = {"seen": other, "began": began, "pull": self.id}
                    moved = connection.execute(
                        f"SELECT {outside.MOVED} FROM hub.pull_record_pull p WHERE id = %(pull)s", asked
                    ).fetchone()
                    assert moved == (held.moves(began),) == (self.told.moves(began),), self.where()

    def where(self) -> str:
        return f"history {self.number}, previous hub {self.previous}, {self.told}"


def test_what_a_read_said_of_one_head_never_speaks_for_another(ops: Ops) -> None:
    """Every case the decision names is met. Red on the old state: a registration kept the row at a head no read had
    shown since, because a read of the head before stood against it."""
    met: Counter[str] = Counter()
    for number in range(1, HISTORIES + 1):
        history = History(ops, number, met)
        for _ in range(STEPS):
            history.step()
    assert len(met) == 10
    assert min(met.values()) > 0, met
