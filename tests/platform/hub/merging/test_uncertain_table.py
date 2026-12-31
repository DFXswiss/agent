"""The table of ADR-1660 section 4, "The states of a request that may hide a merge", as a generated test (Review 2 of
#4445 at 3f45d4e5): every order of up to three events runs against the hub and against a model of the table written
here, which reads nothing of the code under test - each cell's one right outcome follows from the table alone. After
every event both are compared, and at the end of every order the properties of the table hold:

- a merge the hub's facts prove while the request is live is recorded `merged` on it;
- without that proof no request is ever recorded `merged`;
- nothing waits for ever: after the longest wait of the table every request has ended;
- no second merge write is sent: the executor never reads or writes GitHub for a request that waits, and the person's
  next own merge is ordered only where nothing of the request before it can still be written.

Part A drives the executor's request that waits after a refusal that may hide a merge (`W`, and `S` once a cancel
marked it) through a cancel, the facts of the merge, a missing writer, a freeze, a crash of the hub while it held the
request, an ordinary request of the same base whose holder crashed with its lease, and the end of the wait. Part B
drives the person's own merge ordered in place of `S` (`P`, `P+c`, `Pw` of the table) through a cancel, GitHub's
refusal of the write, the facts, the person's next own merge and the waits. Red without the repairs of #4445's Review 2
(findings 2, 3 and 4): a base whose ordinary request crashed held `S` for ever without a writer; a cancel of `P` before
its write ended it at once without the proof that came later; the person's next own merge was refused.

Review 2 of #4452 added the dimensions the table had left out, each with one invariant:

- the order "proof before settlement": the facts of the merge reach the hub and the person approves again - an order or
  the rollout of that merge - before any settlement ran (Part B, no settlement right after `proof`; the rollout orders
  of `ROLLOUT_ORDERS`). Invariant: exactly one record per proven merge, for exactly the pinned head;
- the approval's own state next to the request (`hub.release_request`: `ordered`, also after a refused order after the
  proof), compared after every event of Part B;
- a worker that crashed between GitHub's merge and its record (Part C): the lease taken back without a writer, a cancel,
  the facts and the end of the wait. Invariant: the uncertainty ends only by the proof, the deadline or the person's
  next order, never at once by a cancel.

The follow-up of #4452 added the interleavings the table had left out:

- the settlement commits the proven merge between the rollout's read and its decision (`RACED_ORDERS`). Invariant:
  exactly one record per proven merge;
- a cancel while the worker ran, before its lease is taken back (Part C, the first event meets the running request).
  Invariant: it ends `merged` by the facts, else `cancelled` after the wait, with or without a writer; the facts also
  end a request whose lease was taken back without a cancel.

The second analysis of the follow-up added:

- a second valid release text B of the same head in every live state of the request text A ordered, with A valid or
  expired before the rollout (Part E). Invariant: never a second `merged` record; while A can still be carried out B
  is refused and writes nothing, once A expired B is ordered and refers to A's record;
- a cancel during a retry whose writer cannot read GitHub (`scope_unknown`), Part D in the model of Part C (`Taken`),
  driven on the executor by `test_uncertain_proofs.py`. Invariant: as a cancel while the worker ran.

Where the proof comes from and for which head (the reader's row, the mirror, GitHub's answer) and that no approval works
twice in any encoding are each driven on the real entry points by a test of their own (`test_uncertain_proofs.py`).
The model takes every deadline, reason and state from the table, written here as literals, never from the code under
test (finding 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any, cast
from uuid import uuid4

import pytest

from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import Engine, merged_in_facts, requests_path
from tests.platform.hub.merging.test_executor_workflows import (
    DUE_AGAIN,
    Counted,
    crashed,
    later,
    merge_sha,
    queued,
    run,
    state,
    waiting,
)
from tests.platform.hub.personacts.support import right, settled_meanwhile
from tests.platform.hub.personacts.test_release_own import AGENT, MERGED, Release
from tests.platform.hub.release.support import HEAD, NUMBER, facts, overview_row, pull_facts, release_text


def orders(events: tuple[str, ...], longest: int = 3) -> list[tuple[str, ...]]:
    """Every order of up to `longest` distinct events."""
    return [order for size in range(1, longest + 1) for order in permutations(events, size)]


# --- A: the executor's request that waits for the hub's facts ---------------------------------------------------------

EXECUTOR_EVENTS = ("cancel", "proof", "writer_off", "freeze", "hub_crash", "base_crash", "window")
CONFIRM_SECONDS = 600
"""The longest wait for the facts of a merge (the table: 10 minutes)."""
CONFIRM = timedelta(seconds=CONFIRM_SECONDS)
LEASE = timedelta(seconds=120)
"""A lease of the executor (the table: 2 minutes)."""
UNCONFIRMED = "merge_unconfirmed"
"""The reason of a request that waits for the facts of a merge (the table)."""
SUPERSEDED = "superseded"
"""The reason of a request ended for the person's own merge in its place (the table)."""


@dataclass
class Waits:
    """The model of the table for `W`/`S`: when it began to wait, whether a cancel marked it and the facts prove the
    merge, until when an ordinary request of its base holds the base, and how it ended."""

    began: datetime
    cancel: bool = False
    proof: bool = False
    base_until: datetime | None = None
    end: tuple[str, str | None] | None = None
    proven_live: bool = False
    """The facts proved the merge while the request was still live."""

    def proves(self) -> None:
        self.proof = True
        self.proven_live = self.proven_live or self.end is None

    def passes(self, now: datetime) -> None:
        """One pass of the executor at `now`, by the table: a lease that ran out is taken back first, with or without
        a writer; a base a live lease holds holds the request; else the facts end it `merged`, and the end of the wait
        `cancelled` after a cancel and `failed` without one. A freeze and a missing writer change nothing."""
        if self.base_until is not None and self.base_until < now:
            self.base_until = None
        if self.end is not None or self.base_until is not None:
            return
        if self.proof:
            self.end = ("merged", None)
        elif now - self.began >= CONFIRM:
            self.end = ("cancelled", "cancelled") if self.cancel else ("failed", UNCONFIRMED)

    def row(self) -> tuple[Any, ...]:
        found = ("queued", UNCONFIRMED) if self.end is None else self.end
        return (*found, 0)


@dataclass
class Executed:
    """One order of events on the hub, with its own pull requests."""

    checkpoints: Checkpoints
    number: int
    engine: Engine = field(default_factory=Engine)
    writer: Counted = field(default_factory=Counted)
    subject: str = ""

    def now(self) -> datetime:
        return cast(datetime, self.checkpoints.outbox.hub.clock())

    def apply(self, event: str, model: Waits) -> None:
        desk = self.checkpoints.outbox.desk
        live = model.end is None
        if event == "cancel" and live:
            cancel = f"{requests_path(self.checkpoints)}/{self.subject}/cancel"
            status, body = error(self.checkpoints.scene.writer.browser.post(cancel, json={}))
            assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True), body
            model.cancel = True
        elif event == "proof":
            merged_in_facts(self.checkpoints, self.number, commit="e" * 40)
            model.proves()
        elif event == "writer_off":
            self.writer.on = False
        elif event == "freeze":
            desk.execute(
                "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
                " ON CONFLICT (org_id) DO UPDATE SET frozen = true",
                desk.org,
                self.checkpoints.scene.admin.id,
            )
        elif event == "hub_crash" and live and model.base_until is None:
            desk.execute(  # the hub stopped while `_confirmed` held it: running, its lease ran out a second ago
                "UPDATE hub.merge_request SET state = 'running', claim_id = %s, lease_until = %s WHERE id = %s",
                uuid4(),
                self.now() - timedelta(seconds=1),
                self.subject,
            )
        elif event == "base_crash":
            until = self.now() + LEASE
            desk.execute(  # an ordinary request of another pull request of the base, claimed by a hub that stopped
                "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
                " origin, grant_id, idempotency_key, state, claim_id, lease_until, created_at, updated_at)"
                " SELECT %s, org_id, wg_id, repo, %s, base, head_sha, actor_kind, actor_id, origin, grant_id, %s,"
                " 'running', %s, %s, now(), now() FROM hub.merge_request WHERE id = %s",
                uuid4(),
                self.number + 1,
                f"crashed-{uuid4()}",
                uuid4(),
                until,
                self.subject,
            )
            model.base_until = until
        elif event == "window":
            later(self.checkpoints, CONFIRM_SECONDS)

    def step(self, model: Waits) -> None:
        later(self.checkpoints, DUE_AGAIN)
        run(self.checkpoints, self.engine, self.writer)
        model.passes(self.now())

    def compare(self, model: Waits, after: tuple[str, ...]) -> None:
        assert state(self.checkpoints, self.subject) == model.row(), after
        found = merge_sha(self.checkpoints, self.subject)
        assert found == ("e" * 40 if model.end == ("merged", None) else None), after

    def clean(self) -> None:
        """End what the order left live, so the next order starts on its own; the clock ran hours ahead over all
        orders, so the browser sessions of the scene are kept signed in (`volume/scene.py`)."""
        desk = self.checkpoints.outbox.desk
        desk.execute("UPDATE hub.browser_session SET expires_at = %s", self.now() + timedelta(days=1))
        desk.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', ended_at = now(),"
            " lease_until = NULL, claim_id = NULL WHERE state IN ('queued', 'running')"
        )
        desk.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", desk.org)


@pytest.mark.parametrize("first", EXECUTOR_EVENTS)
def test_every_order_of_events_ends_a_waiting_request_as_the_table_says(checkpoints: Checkpoints, first: str) -> None:
    """Part A, every order of up to three events that begins with `first` (ADR-1660 section 4, "The states of a request
    that may hide a merge", rows of `W` and `S`)."""
    found = [order for order in orders(EXECUTOR_EVENTS) if order[0] == first]
    assert len(found) == 1 + 6 + 30
    for index, order in enumerate(found):
        hub = Executed(checkpoints, 2000 + 2 * index)
        hub.subject, began = waiting(checkpoints, hub.number, hub.engine)
        model = Waits(began)
        for done, event in enumerate(order):
            hub.apply(event, model)
            hub.step(model)
            hub.compare(model, order[: done + 1])
        later(checkpoints, CONFIRM_SECONDS)  # the longest wait of the table, the writer and freeze as they are
        for _ in range(2):
            hub.step(model)
            hub.compare(model, order)
        assert model.end is not None, order  # nothing waits for ever
        assert (model.end[0] == "merged") == model.proven_live, order  # merged exactly where the facts prove it
        assert hub.subject not in hub.writer.reads, order  # never a read of GitHub
        assert [call for call in hub.writer.calls if call[0] == hub.subject] == [], order  # never a second write
        hub.clean()


def test_the_model_of_the_executor_part_is_the_table() -> None:
    """The model itself against cells of the table written out by hand, so a wrong model fails here first."""
    began = datetime(2026, 12, 30)
    cell = Waits(began, cancel=True)
    cell.passes(began + CONFIRM - timedelta(seconds=1))
    before = cell.end
    cell.passes(began + CONFIRM)
    assert (before, cell.end) == (None, ("cancelled", "cancelled"))
    held = Waits(began, base_until=began + LEASE)
    held.proves()
    held.passes(began + LEASE)
    before = held.end  # a lease that has not run out holds the base
    held.passes(began + LEASE + timedelta(seconds=1))
    assert (before, held.end) == (None, ("merged", None))
    plain = Waits(began)
    plain.passes(began + CONFIRM)
    assert plain.end == ("failed", "merge_unconfirmed")


# --- C: an ordinary request whose worker crashed between GitHub's merge and its record --------------------------------

CRASHED_EVENTS = ("cancel", "proof", "window")


@dataclass
class Taken:
    """The model of the table for a request whose worker stopped after its write (`running`, its lease run out), whose
    write may have merged (`L` of the table). The first pass takes the lease back: with a cancel that came while it ran
    it stops (`S`, waiting from that pass), else `lease_expired` with one attempt. A cancel after the take-back stops it
    as well, waiting from the cancel. The facts end it `merged` in every one of these states, with or without a writer;
    a stopped one ends `cancelled` after `CONFIRM` without them, and never at once. Without a writer, a cancel and the
    facts it waits for a writer, as every ordinary request does."""

    running: bool = True
    cancel: bool = False
    stopped: datetime | None = None
    proof: bool = False
    end: tuple[str, str | None] | None = None

    def cancels(self, now: datetime) -> None:
        self.cancel = True
        if not self.running:
            self.stopped = now

    def passes(self, now: datetime) -> None:
        if self.running:  # the lease is taken back first
            self.running = False
            if self.cancel:
                self.stopped = now
        if self.end is not None:
            return
        if self.proof:
            self.end = ("merged", None)
        elif self.stopped is not None and now - self.stopped >= CONFIRM:
            self.end = ("cancelled", "cancelled")

    def row(self) -> tuple[Any, ...]:
        if self.running:
            return ("running", None, 0)
        if self.end is not None:
            return (*self.end, 1)
        return ("queued", "lease_expired" if self.stopped is None else UNCONFIRMED, 1)


@pytest.mark.parametrize("first", CRASHED_EVENTS)
def test_a_request_whose_worker_crashed_after_the_merge_ends_only_by_proof_or_deadline(
    checkpoints: Checkpoints, first: str
) -> None:
    """Part C (Review 2 of #4452, finding 3; review of #4464, point 2): the worker crashed after GitHub merged and
    before it recorded that, and no writer is available. The first event meets the running request before its lease
    is taken back, every later one the request the pass took back (`lease_expired`, one attempt, or `S` after a cancel
    while it ran). A cancel only stops the request, which waits for the facts like `S`; the facts end it `merged` also
    without a cancel. Red before: the cancel ended it `cancelled` at once, although GitHub may have merged it; a
    cancel while it ran left it open for ever without a writer; the facts never ended an uncancelled one without a
    writer."""
    found = [order for order in orders(CRASHED_EVENTS) if order[0] == first]
    assert len(found) == 1 + 2 + 2
    off = Counted(on=False)
    for index, order in enumerate(found):
        hub = Executed(checkpoints, 3000 + 2 * index, writer=off)
        hub.subject = queued(checkpoints, hub.number, hub.engine)
        crashed(checkpoints, hub.subject)  # GitHub merged, the worker stopped before its record
        model = Taken()
        assert state(checkpoints, hub.subject) == model.row(), order
        for done, event in enumerate(order):
            if event == "cancel" and model.end is None:
                cancel = f"{requests_path(checkpoints)}/{hub.subject}/cancel"
                status, body = error(checkpoints.scene.writer.browser.post(cancel, json={}))
                answer = (status, body["state"], body["cancel_requested"])
                assert answer == (200, "running" if model.running else "queued", True), order
                assert model.running or body["reason"] == UNCONFIRMED, order
                model.cancels(hub.now())
            elif event == "proof":
                merged_in_facts(checkpoints, hub.number, commit="e" * 40)
                model.proof = True
            else:
                later(checkpoints, CONFIRM_SECONDS)
            later(checkpoints, DUE_AGAIN)
            run(checkpoints, hub.engine, off)
            model.passes(hub.now())
            assert state(checkpoints, hub.subject) == model.row(), order[: done + 1]
        later(checkpoints, CONFIRM_SECONDS)
        for _ in range(2):
            later(checkpoints, DUE_AGAIN)
            run(checkpoints, hub.engine, off)
            model.passes(hub.now())
            assert state(checkpoints, hub.subject) == model.row(), order
        # the uncertainty ends by the proof, with or without a cancel, or by the deadline after a cancel, never at once
        assert (model.end is not None) == ("cancel" in order or "proof" in order), order
        assert model.end != ("merged", None) or "proof" in order, order  # never merged without the facts
        assert merge_sha(checkpoints, hub.subject) == ("e" * 40 if model.end == ("merged", None) else None), order
        assert (off.reads, off.calls) == ([], []), order
        hub.clean()


# --- B: the person's own merge in place of a stopped request ----------------------------------------------------------

PERSON_EVENTS = ("cancel", "write", "proof", "again", "window")
UNCLEAR = timedelta(minutes=10)
ANSWER_WITHIN = timedelta(minutes=16)
WRITE_WITHIN = timedelta(minutes=14)
WINDOW = timedelta(seconds=601)
GAVE_UP = "act_unanswered"


@dataclass
class Act:
    """The model of the table for one request of the person's own merge (`P`): when the uncertainty it carries began
    (`unconfirmed_at`) and its act was ordered, whether a cancel marked it and its write was sent, GitHub's answer (or
    none, then `act_unanswered` after `ANSWER_WITHIN`) and how it ended."""

    began: datetime
    created: datetime
    cancel: bool = False
    written: bool = False
    outcome: str | None = None
    answered: datetime | None = None
    end: tuple[str, str | None, str | None] | None = None

    def settles(self, now: datetime, proof: bool) -> None:
        """One pass of `personacts.settle` at `now`, by the table: the facts end it `merged`; a cancel before its write
        ends it `cancelled` once `UNCLEAR` passed since its mark; every refusal - GitHub's, or none within
        `ANSWER_WITHIN` - ends it `refused` once `UNCLEAR` passed since that answer."""
        if self.end is not None:
            return
        if self.outcome is None and self.created + ANSWER_WITHIN < now:
            self.outcome, self.answered = GAVE_UP, self.created + ANSWER_WITHIN
        if proof:
            self.end = ("merged", None, MERGED)
        elif self.cancel and not self.written:
            if self.began + UNCLEAR <= now:
                self.end = ("cancelled", "cancelled", None)
        elif self.outcome is not None and self.answered is not None and self.answered + UNCLEAR <= now:
            self.end = ("refused", self.outcome, None)

    def gives_way(self) -> bool:
        """Nothing of this request can be written any more: GitHub refused its write, or a cancel came before it. An
        act without an answer may still be written (`act_unanswered`), so it holds the pull request."""
        return self.end is None and (self.outcome == "act_refused" or (self.cancel and not self.written))

    def row(self) -> tuple[Any, ...]:
        state, reason, sha = ("queued", None, None) if self.end is None else self.end
        return (state, reason, True, sha)


def _stopped(release: Release) -> str:
    """The executor's request of the release pull request that waits for the hub's facts after a refusal that may hide
    a merge, stopped by a cancel (`S`)."""
    ident = str(uuid4())
    release.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, idempotency_key, state, reason, cancel_requested, unconfirmed_at, created_at, updated_at)"
        " VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'main', %s, 'user', %s, 'release', %s, %s, 'queued',"
        " 'merge_unconfirmed', true, now(), now(), now())",
        ident,
        release.desk.org,
        release.desk.wg,
        NUMBER,
        HEAD,
        release.writer.id,
        str(uuid4()),
        f"stopped-{ident}",
    )
    return ident


def _rows(release: Release) -> dict[str, tuple[Any, ...]]:
    found = release.desk.rows(
        "SELECT id::text, state, reason, person_act IS NOT NULL, merge_sha FROM hub.merge_request"
    )
    return {str(row[0]): tuple(row[1:]) for row in found}


@dataclass
class Person:
    """One order of events on the hub's release scene: the stopped request, the person's requests in their order and
    the device requests of their acts."""

    release: Release
    stopped: str = ""
    acts: list[tuple[str, str, Act]] = field(default_factory=list)
    proof: bool = False
    proven_live: bool = False
    """The facts proved the merge while a request of the person was still live."""
    recorded: bool = False
    """The rollout of the merge recorded it on a request of its own: none before it was live at the proof."""

    def now(self) -> datetime:
        return cast(datetime, self.release.hub.clock())

    def order(self, began: datetime | None) -> None:
        """The person's approval of the release text with a new gesture of their key and a new act."""
        release = self.release
        before = set(_rows(release))
        envelope = release.sealed()
        status, body = release.approve(
            *release.own()["conditions"], sealed=envelope, signature=release.key.approve(release.text)
        )
        assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
        [mine] = set(_rows(release)) - before
        now = self.now()
        self.acts.append((mine, str(envelope["header"]["id"]), Act(now if began is None else began, now)))

    def read_again(self) -> None:
        """The hub's background reads of the open release pull request, its facts and the person's right at the hub's
        time now, as its jobs keep them while time passes: they change nothing the table depends on."""
        checkpoints = self.release.checkpoints
        facts(checkpoints)
        pull_facts(checkpoints, approvals=0)
        overview_row(checkpoints)
        right(checkpoints, "admin", name=AGENT)

    def apply(self, event: str) -> None:
        release = self.release
        mine, device, act = self.acts[-1]
        if event in ("write", "again") and not self.proof:
            self.read_again()
        if event == "cancel" and act.end is None:
            cancel = f"/v1/workgroups/{release.checkpoints.scene.wg}/merge-requests/{mine}/cancel"
            status, body = error(release.writer.browser.post(cancel, json={}))
            assert (status, body["state"], body["cancel_requested"]) == (200, "queued", True), body
            act.cancel = True
        elif event == "write" and act.end is None and not act.cancel and not act.written and not self.proof:
            if self.now() - act.created < WRITE_WITHIN and act.outcome is None:
                assert release.may(device)[1]["state"] == "write"
                release.answer(device, "act_refused")  # GitHub refused: its merge had gone through, or not
                act.written, act.outcome, act.answered = True, "act_refused", self.now()
        elif event == "proof":
            release.merged_on_github()
            self.proof = True
            self.proven_live = self.proven_live or act.end is None
        elif event == "again" and act.end is None:
            self.again()
        elif event == "rollout" and self.proof:
            self.rollout()
        elif event == "raced" and self.proof:
            self.raced()
        elif event == "window":
            release.hub.clock.advance(WINDOW.total_seconds())

    def refused(self) -> None:
        """An approval of the person that orders nothing: refused, and no merge request changes."""
        release = self.release
        before = _rows(release)
        status, _body = release.approve(
            *release.own(fresh=False)["conditions"],
            sealed=release.sealed(),
            signature=release.key.approve(release.text),
        )
        assert status != 200
        assert _rows(release) == before

    def again(self) -> None:
        """The person's next own order. After the facts proved the merge and before any settlement, it finds the pull
        request no longer open: refused, nothing changes, and the waiting request ends `merged` by the facts. Else the
        page reads what the jobs worked out first, at the same time: a request that gives way ends and the new one
        takes its place with the mark on, any other refuses the order."""
        if self.proof:
            self.refused()
            return
        self.settle()
        act = self.acts[-1][2]
        if act.end is not None:
            return
        if not act.gives_way():
            self.refused()
            return
        refused = act.outcome == "act_refused"
        act.end = ("refused", act.outcome, None) if refused else ("cancelled", SUPERSEDED, None)
        self.order(act.began)  # carries the mark of the request it replaced on

    def rollout(self) -> None:
        """The person's approval of the rollout of the merge the facts prove, with a new gesture, before any settlement
        after the proof. By the table: the request that only waits for the facts (it gives way) ends `merged` and is
        the rollout's record; one that ended without a merge leaves the record to a new request; a live one that may
        still be written and a merged one refuse it, writing nothing."""
        release = self.release
        mine, _device, act = self.acts[-1]
        before = _rows(release)
        status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
        after = _rows(release)
        if (act.end is None and not act.gives_way()) or (act.end is not None and act.end[0] == "merged"):
            assert status != 200, body
            assert after == before
            return
        assert (status, body["merge_request"]["state"], body["merge_request"]["merge_sha"]) == (200, "merged", MERGED)
        if act.end is None:  # the waiting request is the record of the merge: no second one
            assert body["merge_request"]["id"] == mine
            assert set(after) == set(before)
            act.end = ("merged", None, MERGED)
            return
        [new] = set(after) - set(before)
        now = self.now()
        self.acts.append((new, "", Act(now, now, end=("merged", None, MERGED))))
        self.recorded = True

    def raced(self) -> None:
        """The rollout of the merge the facts prove, as `rollout`, while the settlement of the persons' acts runs in a
        transaction of its own and commits between the rollout's read and its decision (follow-up of #4452, point 1).
        By the table the settlement ends a live request `merged` by the facts; the rollout then finds that record: it
        answers with it or refuses, and records nothing of its own. A request that ended without a merge before leaves
        the record to the rollout, as without the race. Either way one record of the merge."""
        release = self.release
        mine, _device, act = self.acts[-1]
        live, yields = act.end is None, act.gives_way()
        before = _rows(release)
        with pytest.MonkeyPatch.context() as patch:
            ended = settled_meanwhile(patch, release.hub)
            status, body = release.approve(
                "merged_on_github", rollout=True, signature=release.key.approve(release.text)
            )
        after = _rows(release)
        if act.end is None or act.end[0] == "merged":
            assert sum(ended) <= (1 if live else 0), (ended, body)  # where it ran, it ended only the live request
            assert not yields or (ended, status) == ([1], 200), (ended, body)  # the race took place, one record
            act.end = ("merged", None, MERGED)
            assert status != 200 or (body["merge_request"]["id"], body["merge_request"]["state"]) == (mine, "merged")
            assert set(after) == set(before)  # no record of its own
            return
        assert (status, body["merge_request"]["state"], body["merge_request"]["merge_sha"]) == (200, "merged", MERGED)
        [new] = set(after) - set(before)
        now = self.now()
        self.acts.append((new, "", Act(now, now, end=("merged", None, MERGED))))
        self.recorded = True

    def settle(self) -> None:
        self.release.settle()
        for _mine, _device, act in self.acts:
            act.settles(self.now(), self.proof)

    def compare(self, after: tuple[str, ...]) -> None:
        found = _rows(self.release)
        assert found.pop(self.stopped) == ("cancelled", SUPERSEDED, False, None), after
        assert found == {mine: act.row() for mine, _device, act in self.acts}, after
        began = self.acts[0][2].began
        placed = [mine for mine, device, _act in self.acts if device]  # the rollout's own record carries no mark
        marked = "SELECT unconfirmed_at FROM hub.merge_request WHERE id = ANY(%s::uuid[])"
        marks = self.release.desk.rows(marked, placed)
        assert {row[0] for row in marks} == {began}, after  # every request in its place carries the first mark on
        [(approval,)] = self.release.desk.rows("SELECT state FROM hub.release_request")
        assert approval == "ordered", after  # the approval's own state next to the request: no refusal changes it


def drive(checkpoints: Checkpoints, order: tuple[str, ...]) -> None:
    """One order of Part B: no settlement runs right after the facts of the merge arrive (`proof`), so the event after
    them meets the request before its settlement, as a job that runs later would (the order "proof before
    settlement")."""
    person = Person(Release(checkpoints))
    person.stopped = _stopped(person.release)
    person.order(None)
    person.settle()
    person.compare(())
    for done, event in enumerate(order):
        person.apply(event)
        if event != "proof":
            person.settle()
        person.compare(order[: done + 1])
    person.release.hub.clock.advance((ANSWER_WITHIN + 2 * UNCLEAR).total_seconds())  # the longest wait of the table
    person.settle()
    person.compare(order)
    ended = [act.end for _mine, _device, act in person.acts]
    assert None not in ended, order  # nothing waits for ever
    merged = [end for end in ended if end is not None and end[0] == "merged"]
    # exactly one record per proven merge, at the pinned head with its commit (`compare`), else none
    assert len(merged) == (1 if person.proven_live or person.recorded else 0), order


@pytest.mark.parametrize("order", orders(PERSON_EVENTS), ids="-".join)
def test_every_order_of_events_ends_the_persons_merge_in_place_of_a_stopped_one_as_the_table_says(
    checkpoints: Checkpoints, order: tuple[str, ...]
) -> None:
    """Part B (ADR-1660 section 4, "The states of a request that may hide a merge", rows of `P`, `P+c` and `Pw`)."""
    drive(checkpoints, order)


ROLLOUT_ORDERS = [
    order
    for order in orders((*PERSON_EVENTS, "rollout"))
    if "rollout" in order and "proof" in order and order.index("proof") < order.index("rollout")
]
"""The orders of Part B with the rollout of the merge after its facts arrived (a rollout before them is refused like
any approval of a merge GitHub has not made)."""


@pytest.mark.parametrize("order", ROLLOUT_ORDERS, ids="-".join)
def test_a_rollout_after_the_proof_records_the_merge_exactly_once(
    checkpoints: Checkpoints, order: tuple[str, ...]
) -> None:
    """Part B with the rollout (Review 2 of #4452, finding 2): the facts prove the merge before the request that waits
    for them is settled, and the person approves the rollout of that merge. Red before: the rollout inserted a `merged`
    request of its own and the waiting one ended `merged` as well, two records of one merge."""
    assert len(ROLLOUT_ORDERS) == 1 + 4 * 3
    drive(checkpoints, order)


RACED_ORDERS = [tuple("raced" if event == "rollout" else event for event in order) for order in ROLLOUT_ORDERS]
"""The orders of the rollout with the settlement committing between the rollout's read and its decision."""


@pytest.mark.parametrize("order", RACED_ORDERS, ids="-".join)
def test_a_rollout_that_a_settlement_overtakes_records_the_merge_exactly_once(
    checkpoints: Checkpoints, order: tuple[str, ...]
) -> None:
    """Part B with the rollout and the settlement interleaved (follow-up of #4452, point 1): the settlement commits the
    proven merge after the rollout read that the waiting request gives way and before the rollout decided. Red at
    cd337be1: the rollout found no live request any more and inserted a second `merged` record."""
    assert len(RACED_ORDERS) == 1 + 4 * 3
    drive(checkpoints, order)


# --- E: a second release text while the merge the first one ordered is live -------------------------------------------

LIVE_STATES = ("lease_expired", "running", "waiting", "stopped", "queued", "person")
"""The live states of the table the request text A ordered may be in when the hub's facts prove its merge: `L` (its
lease taken back after a crash, one attempt), still running under a live lease, `W`, `S`, an ordinary queued request
and the person's own `P` whose act may still be written."""
_STATE = {
    "lease_expired": "attempts = 1, reason = 'lease_expired'",
    "running": (
        "state = 'running', attempts = 1, claim_id = gen_random_uuid(), lease_until = now() + interval '1 hour'"
    ),
    "waiting": "attempts = 1, reason = 'merge_unconfirmed', unconfirmed_at = now()",
    "stopped": "attempts = 1, reason = 'merge_unconfirmed', unconfirmed_at = now(), cancel_requested = true",
    "queued": "attempts = 0",
}
"""The executor's states as rows; such a request carries no act of the person, so it names a grant (a UUIDv7, as the
contract of the answer wants)."""


@dataclass(frozen=True)
class SecondText:
    """The model of the table for a rollout under another valid text B of the same pull request and head, after the
    facts proved the merge text A ordered and before any settlement (follow-up of #4452, points 1 and 3 of the second
    analysis): the merge has exactly one record, never a second one. A running request is its worker's to end, so the
    rollout is refused for the moment (`duplicate`) and works once it ended. Every queued request the facts prove ends
    `merged` and is the record. While A can still be carried out (its text is valid) A owns that record and B is
    refused (`request_ordered`), writing nothing; once A expired, B is ordered and refers to A's record without owning
    it, so a valid text can always roll the merge out."""

    live: str
    first_valid: bool

    def outcome(self) -> tuple[int, str | None]:
        """The answer's status and refusal; a refusal changes no row."""
        if self.live == "running":
            return 409, "duplicate"
        if self.first_valid:
            return 409, "request_ordered"
        return 200, None


def _first_order(release: Release, live: str) -> str:
    """Text A orders the merge with the person's own act, which is not answered; the request is then put in the live
    state `live` of the table."""
    before = set(_rows(release))
    status, body = release.approve(
        *release.own()["conditions"], sealed=release.sealed(), signature=release.key.approve(release.text)
    )
    assert (status, body["state"], body["merge_request"]["state"]) == (200, "ordered", "queued"), body
    [mine] = set(_rows(release)) - before
    if live != "person":
        release.desk.execute(
            "UPDATE hub.merge_request SET person_act = NULL,"
            " grant_id = overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid,"
            f" {_STATE[live]} WHERE id = %s",
            mine,
        )
    return mine


def _release_rows(release: Release) -> list[tuple[Any, ...]]:
    return release.desk.rows("SELECT id, state, merge_request_id FROM hub.release_request ORDER BY created_at, id")


@pytest.mark.parametrize("first_valid", [True, False], ids=["valid", "expired"])
@pytest.mark.parametrize("live", LIVE_STATES)
def test_a_second_text_records_the_merge_once_in_every_live_state(
    checkpoints: Checkpoints, live: str, first_valid: bool
) -> None:
    """Part E: text A orders the merge, the request is in the live state `live`, GitHub merged and the hub's facts
    prove it; A is still valid or expired; the person approves the rollout under another valid text B before any
    settlement. Red at 39aeacad: in `L`, running, `W`, an ordinary queued request and `P` the rollout inserted a second
    `merged` record beside the live request; once A expired, every B was refused `request_ordered` for ever."""
    release = Release(checkpoints)
    release.text = release_text(release.hub.clock(), hours=12 if first_valid else 1)
    release.seq, release.signed = release.target.propose(release.text)
    first = release.text
    mine = _first_order(release, live)
    release.merged_on_github()
    if not first_valid:
        release.hub.clock.advance(timedelta(hours=2).total_seconds())  # A expired; the person's right read again
        right(checkpoints, "admin", name=AGENT)
    release.text = release_text(release.hub.clock())  # the device proposes text B of the same head
    release.seq, release.signed = release.target.propose(release.text)
    before = (_rows(release), _release_rows(release))
    status, body = release.approve("merged_on_github", rollout=True, signature=release.key.approve(release.text))
    wanted, refusal = SecondText(live, first_valid).outcome()
    assert status == wanted, body
    merged = "SELECT id::text, head_sha, merge_sha FROM hub.merge_request WHERE state = 'merged'"
    if refusal is not None:
        assert body["detail"]["reason"] == refusal, body
        assert (_rows(release), _release_rows(release)) == before  # nothing written
        assert release.desk.rows(merged) == []
        return
    assert (body["state"], body["merge_request"]["id"], body["merge_request"]["state"]) == ("ordered", mine, "merged")
    assert release.desk.rows(merged) == [(mine, HEAD, MERGED)]  # one record: the request A ordered
    owners = release.desk.rows(
        "SELECT text = %s, state, merge_request_id::text, merge_owner FROM hub.release_request ORDER BY created_at, id",
        first,
    )
    assert owners == [(True, "ordered", mine, True), (False, "ordered", mine, False)]  # A owns it, B refers to it


def test_the_model_of_the_second_text_is_the_table() -> None:
    """The model of Part E against cells of the table written out by hand."""
    assert SecondText("lease_expired", first_valid=True).outcome() == (409, "request_ordered")
    assert SecondText("lease_expired", first_valid=False).outcome() == (200, None)
    assert SecondText("running", first_valid=False).outcome() == (409, "duplicate")
    assert SecondText("person", first_valid=True).outcome() == (409, "request_ordered")
    assert len(LIVE_STATES) == 6


def test_the_model_of_the_crashed_part_is_the_table() -> None:
    """The model of Part C against cells of the table written out by hand."""
    began = datetime(2026, 12, 30)
    ran = Taken()
    ran.cancels(began)  # a cancel while the worker ran only marks it
    assert (ran.row(), ran.stopped) == (("running", None, 0), None)
    ran.passes(began + LEASE)  # the take-back stops it from then
    assert (ran.row(), ran.stopped) == (("queued", UNCONFIRMED, 1), began + LEASE)
    ran.passes(began + LEASE + CONFIRM - timedelta(seconds=1))
    before = ran.end
    ran.passes(began + LEASE + CONFIRM)
    assert (before, ran.end) == (None, ("cancelled", "cancelled"))
    proven = Taken()
    proven.passes(began)
    assert proven.row() == ("queued", "lease_expired", 1)  # without a writer, a cancel and the facts it waits
    proven.proof = True
    proven.passes(began + timedelta(seconds=1))
    assert proven.end == ("merged", None)  # the facts end it without a writer and without a cancel
    # Part D: a cancel during a retry whose writer cannot read GitHub (`scope_unknown`) stops it like one while it ran
    unknown = Taken()
    unknown.cancels(began)
    unknown.passes(began + timedelta(seconds=1))
    assert unknown.row() == ("queued", UNCONFIRMED, 1)
    unknown.passes(began + timedelta(seconds=1) + CONFIRM)
    assert unknown.end == ("cancelled", "cancelled")


def test_the_model_of_the_person_part_is_the_table() -> None:
    """The model itself against cells of the table written out by hand."""
    began = datetime(2026, 12, 30)
    marked = Act(began, began, cancel=True)
    marked.settles(began + UNCLEAR - timedelta(seconds=1), proof=False)
    assert (marked.end, marked.gives_way()) == (None, True)
    marked.settles(began + UNCLEAR, proof=False)
    assert marked.end == ("cancelled", "cancelled", None)
    silent = Act(began, began)
    silent.settles(began + ANSWER_WITHIN + timedelta(seconds=1), proof=False)
    assert (silent.end, silent.outcome, silent.gives_way()) == (None, GAVE_UP, False)
    silent.settles(began + ANSWER_WITHIN + UNCLEAR, proof=False)
    assert silent.end == ("refused", GAVE_UP, None)
    refused = Act(began, began, written=True, outcome="act_refused", answered=began)
    assert refused.gives_way()
    refused.settles(began + timedelta(minutes=1), proof=True)
    assert refused.end == ("merged", None, MERGED)
