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
its write ended it at once without the proof that came later; the person's next own merge was refused."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import permutations
from typing import Any, cast
from uuid import uuid4

import pytest

from agent_hub.merging import executor, requests
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import Engine, merged_in_facts, requests_path
from tests.platform.hub.merging.test_executor_workflows import DUE_AGAIN, Counted, later, merge_sha, run, state, waiting
from tests.platform.hub.personacts.support import right
from tests.platform.hub.personacts.test_release_own import AGENT, MERGED, Release
from tests.platform.hub.release.support import HEAD, NUMBER, facts, overview_row, pull_facts


def orders(events: tuple[str, ...], longest: int = 3) -> list[tuple[str, ...]]:
    """Every order of up to `longest` distinct events."""
    return [order for size in range(1, longest + 1) for order in permutations(events, size)]


# --- A: the executor's request that waits for the hub's facts ---------------------------------------------------------

EXECUTOR_EVENTS = ("cancel", "proof", "writer_off", "freeze", "hub_crash", "base_crash", "window")
CONFIRM = timedelta(seconds=executor.CONFIRM_SECONDS)
LEASE = timedelta(seconds=executor.LEASE_SECONDS)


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
            self.end = ("cancelled", "cancelled") if self.cancel else ("failed", executor.MERGE_UNCONFIRMED)

    def row(self) -> tuple[Any, ...]:
        found = ("queued", executor.MERGE_UNCONFIRMED) if self.end is None else self.end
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
            later(self.checkpoints, executor.CONFIRM_SECONDS)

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
        later(checkpoints, executor.CONFIRM_SECONDS)  # the longest wait of the table, the writer and freeze as they are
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
    assert plain.end == ("failed", executor.MERGE_UNCONFIRMED)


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
        elif event == "again" and act.end is None and not self.proof:
            self.settle()  # the page reads what the jobs worked out first, at the same time
            act = self.acts[-1][2]
            if act.end is not None:
                return
            if act.gives_way():
                refused = act.outcome == "act_refused"
                act.end = ("refused", act.outcome, None) if refused else ("cancelled", requests.SUPERSEDED, None)
                self.order(act.began)  # carries the mark of the request it replaced on
            else:
                before = _rows(release)
                status, _body = release.approve(
                    *release.own(fresh=False)["conditions"],
                    sealed=release.sealed(),
                    signature=release.key.approve(release.text),
                )
                assert status != 200
                assert _rows(release) == before
        elif event == "window":
            release.hub.clock.advance(WINDOW.total_seconds())

    def settle(self) -> None:
        self.release.settle()
        for _mine, _device, act in self.acts:
            act.settles(self.now(), self.proof)

    def compare(self, after: tuple[str, ...]) -> None:
        found = _rows(self.release)
        assert found.pop(self.stopped) == ("cancelled", requests.SUPERSEDED, False, None), after
        assert found == {mine: act.row() for mine, _device, act in self.acts}, after
        began = self.acts[0][2].began
        marks = self.release.desk.rows("SELECT unconfirmed_at FROM hub.merge_request WHERE person_act IS NOT NULL")
        assert {row[0] for row in marks} == {began}, after  # every request in its place carries the first mark on


@pytest.mark.parametrize("order", orders(PERSON_EVENTS), ids="-".join)
def test_every_order_of_events_ends_the_persons_merge_in_place_of_a_stopped_one_as_the_table_says(
    checkpoints: Checkpoints, order: tuple[str, ...]
) -> None:
    """Part B (ADR-1660 section 4, "The states of a request that may hide a merge", rows of `P`, `P+c` and `Pw`)."""
    person = Person(Release(checkpoints))
    person.stopped = _stopped(person.release)
    person.order(None)
    person.settle()
    person.compare(())
    for done, event in enumerate(order):
        person.apply(event)
        person.settle()
        person.compare(order[: done + 1])
    person.release.hub.clock.advance((ANSWER_WITHIN + 2 * UNCLEAR).total_seconds())  # the longest wait of the table
    person.settle()
    person.compare(order)
    ended = [act.end for _mine, _device, act in person.acts]
    assert None not in ended, order  # nothing waits for ever
    merged = [end for end in ended if end is not None and end[0] == "merged"]
    assert len(merged) == (1 if person.proven_live else 0), order  # the proven merge on one request, else on none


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
