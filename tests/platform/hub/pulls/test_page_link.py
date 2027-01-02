"""U-HUB-pulls (PR-2319): the job `pulls.page_link` (`agent_hub.pulls.page_link`) puts the address of a pull request's
page first in the text of a pull request opened or edited on GitHub itself, on a real PostgreSQL: the repositories are
rows of `hub.core_repo` and the stored deliveries rows of `hub.github_delivery_raw`; only the GitHub writer is a double.
A delivery notes the pull request; right before the write the job reads the current text, writes nothing when its line
is first and else one write of exactly that read text with the line first; a request without a decision is tried again
with a fresh read, at most `RETRY_MAX` times; the settling counts from the moment of noting; a start of the process and
a note left out for the bound are covered by the bounded sweep of the stored deliveries; nothing while the switch
`pull_page_link` is off; the path of the coordination executor with the operation `pull.text`, which writes exactly the
field `body`."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import Target
from agent_hub.dfx_app import identity
from agent_hub.dfx_app.provider import DfxAppError, ScopedClient
from agent_hub.features import PULL_PAGE_LINK, TASK_TODOS, Switches
from agent_hub.pulls import handoff, jobs, page_link
from agent_hub.webhooks import deliveries, relay, store
from agent_runner.github import pull_page
from tests.platform.hub.conftest import FIXED_NOW

Connection = psycopg.Connection[Any]
ORG = "01a2a311-0000-7000-8000-0000000000aa"
OTHER_ORG = "01a2a311-0000-7000-8000-0000000000bb"
REPO = "dfxswiss/agent"
"""The repository as the hub keeps it (lower case, the check of `hub.core_repo.full_name`)."""
TYPED = "DFXswiss/Agent"
"""The repository as GitHub's payload names it."""
ORIGIN = "https://agent.example.org"
LINE = f"{ORIGIN}/github/{REPO}/pull/12"
NOW = FIXED_NOW
LATER = NOW + timedelta(seconds=page_link.SETTLE_SECONDS + 1)
CURRENT = "EN:\nOne."
"""The text GitHub holds for a pull request the double was told nothing else of."""


class Pool:
    """The pool the job takes, over the test's one writer connection of the migrated test database."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    @contextlib.contextmanager
    def connection(self) -> Iterator[Connection]:
        yield self._connection


@pytest.fixture
def pool(writer: Connection) -> Pool:
    return Pool(writer)


class Hooked(Pool):
    """The pool of the job whose connection calls `during` once, right before the first statement `sql` runs: what the
    relay notes while the job's statement runs."""

    def __init__(self, connection: Connection, sql: str, during: Callable[[], None]) -> None:
        super().__init__(connection)
        self._sql, self._during = sql, during
        self.called = False

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        yield self

    def transaction(self) -> Any:
        return self._connection.transaction()

    def execute(self, sql: str, params: Any = None) -> Any:
        if sql == self._sql and not self.called:
            self.called = True
            self._during()
        return self._connection.execute(sql, params)


def repo(
    writer: Connection, *, name: str = REPO, org: str = ORG, coordinated: bool = True, listed: bool = True
) -> None:
    """A row of the hub's list of repositories (`hub.core_repo`)."""
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private,"
        " coordinated) VALUES (%s, %s, %s, %s, %s, 'ok', 60, false, %s)",
        (uuid4(), org, name, NOW - timedelta(days=1), None if listed else NOW - timedelta(hours=1), coordinated),
    )


def payload(
    action: str = "opened",
    body: str | None = "EN:\nOne.",
    *,
    number: int = 12,
    name: str = TYPED,
    sender: str = "a-person",
    state: str = "open",
) -> dict[str, Any]:
    """A `pull_request` delivery as GitHub sends it."""
    return {
        "action": action,
        "pull_request": {"number": number, "body": body, "state": state},
        "repository": {"full_name": name},
        "sender": {"login": sender},
    }


def stored(
    writer: Connection,
    seq: int,
    found: dict[str, Any],
    received: datetime,
    *,
    event: str = "pull_request",
    hook: UUID | None = None,
    raw: bytes | None = None,
) -> None:
    """A stored delivery (`hub.github_delivery_raw`), of an `owner` hook unless `hook` names another; its body `raw`
    when given (with the action of `found`), else `found` as JSON."""
    body = json.dumps(found).encode() if raw is None else raw
    writer.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers,"
        " body, size, digest, received_at) VALUES (%s, %s, %s, %s, %s, 'dfxswiss', 'dfxswiss/agent', '{}', %s, %s,"
        " %s, %s)",
        (
            seq,
            f"d-{seq}",
            hook or uuid4(),
            event,
            found.get("action"),
            body,
            len(body),
            hashlib.sha256(body).digest(),
            received,
        ),
    )


def app_hook(owner: Connection) -> UUID:
    """A hook of the kind `app` (`hub.github_hook`, ADR-1937 W2): its deliveries are stored, never noted while
    `webhooks.relay.APP_HOOK_HANDOFF` is off."""
    hook = uuid4()
    owner.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, kind, app_id)"
        " VALUES (%s, 'dfxswiss', %s, %s, %s, 'app', 6080269)",
        (hook, b"s" * 32, NOW - timedelta(days=1), uuid4()),
    )
    return hook


class Writer:
    """The coordination writer double: acting for `ORG`, its scope known. It keeps the text GitHub holds per pull
    request (`current`, `CURRENT` unless told otherwise), answers a read with it (or with `read_outcome`), records each
    read and each written text, and a done write replaces the text GitHub holds."""

    def __init__(
        self,
        *,
        acting: bool = True,
        permits: bool = True,
        outcome: str = machine.DONE_WRITE,
        known: bool = True,
        decides: bool = True,
        read_outcome: str | None = None,
    ) -> None:
        self.decided = decides
        self.acting, self._permits, self.outcome, self.scope_known = acting, permits, outcome, known
        self.read_outcome = read_outcome
        self.current: dict[int, str] = {}
        self.reads: list[Target] = []
        self.texts: list[tuple[Target, str]] = []

    def available(self) -> bool:
        return self.acting

    def known(self) -> bool:
        return self.scope_known

    def organizations(self) -> frozenset[str]:
        return frozenset({ORG}) if self.acting else frozenset()

    def permission(self, org: str, name: str) -> bool | None:
        return self._permits if self.decided else None

    def read(self, target: Target) -> tuple[str | None, str]:
        self.reads.append(target)
        if self.read_outcome is not None:
            return self.read_outcome, ""
        return None, self.current.get(target.number, CURRENT)

    def text(self, target: Target, body: str) -> str:
        self.texts.append((target, body))
        if self.outcome == machine.DONE_WRITE:
            self.current[target.number] = body
        return self.outcome


def fresh() -> page_link.Pending:
    """A pending set of a process that swept already (no stored delivery is noted again by surprise)."""
    pending = page_link.Pending()
    pending.switch(True)
    pending.started = True
    return pending


def run(pool: Pool, pending: page_link.Pending, writer: Writer, now: datetime = LATER) -> dict[str, int]:
    return page_link.run_pass(pool, now, writer, on=True, origin=ORIGIN, pending=pending)


def decided(pending: page_link.Pending, now: datetime) -> list[page_link.Noted]:
    """The settled notes, taken and decided at once (`Pending.due`, `Pending.release`): their room is free again."""
    found = pending.due(now)
    for noted in found:
        pending.release(noted)
    return found


def where(pending: page_link.Pending) -> tuple[int | None, int | None, int | None]:
    """The sweep's `sweep_from`, `sweep_until` and `position` as their declared types, after a test set them."""
    return pending.sweep_from, pending.sweep_until, pending.position


# ------------------------------------------------------------------------------------------------- one read, one write


def test_a_text_without_the_line_gets_it_in_one_write_of_the_text_read_right_before(
    writer: Connection, pool: Pool
) -> None:
    """The delivery notes the pull request; the job reads the current text and writes exactly that text with the line
    first - a person's edit since the delivery is kept, the delivery's own text is not written."""
    repo(writer)
    pending, double = fresh(), Writer()
    double.current[12] = "EN:\nRead right before the write."
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    target = Target(repo=REPO, number=12, org=ORG)  # the repository as the hub keeps it, in any case of the payload
    assert double.reads == [target]
    assert double.texts == [(target, f"{LINE}\n\nEN:\nRead right before the write.")]
    assert len(pending) == 0


def test_a_delivery_whose_text_has_the_line_first_costs_no_read_and_no_write(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload("edited", f"{LINE}\n\nEN:\nOne."), 6, NOW)
    assert run(pool, pending, double) == {page_link.PRESENT: 1}
    assert (double.reads, double.texts) == ([], [])


def test_a_read_text_with_the_line_first_costs_no_write(writer: Connection, pool: Pool) -> None:
    """The delivery's text has no line, but the text GitHub holds now has it (a later write of the runner or of a
    person): nothing is written."""
    repo(writer)
    pending, double = fresh(), Writer()
    double.current[12] = f"{LINE}\n\nEN:\nOne."
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.PRESENT: 1}
    assert len(double.reads) == 1
    assert double.texts == []


def test_a_closed_pull_request_is_left_as_it_is(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer(read_outcome=page_link.CLOSED)
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.CLOSED: 1}
    assert double.texts == []
    assert len(pending) == 0


def test_a_delivery_that_names_the_pull_request_closed_costs_no_read(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload("edited", state="closed"), 5, NOW)
    assert run(pool, pending, double) == {page_link.CLOSED: 1}
    assert (double.reads, double.texts) == ([], [])
    assert len(pending) == 0


def test_an_empty_description_gets_the_line_alone(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    double.current[12] = ""
    pending.note("pull_request", payload(body=None), 5, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), LINE)]


@pytest.mark.parametrize(
    ("case", "outcome"),
    [
        ("none", page_link.NOT_COORDINATED),
        ("unlisted", page_link.NOT_COORDINATED),
        ("uncoordinated", page_link.NOT_COORDINATED),
        ("other_org", page_link.NOT_COORDINATED),
        ("other_name", page_link.NOT_COORDINATED),
        ("no_writer", page_link.WAITING),
        ("out_of_scope", "refused:not_found"),
        ("refused", "refused:http_403"),
        ("read_refused", "refused:http_404"),
    ],
)
def test_nothing_is_read_or_written_outside_the_coordinated_repositories_or_without_the_writer(
    writer: Connection, pool: Pool, case: str, outcome: str
) -> None:
    if case == "unlisted":
        repo(writer, listed=False)
    elif case == "uncoordinated":
        repo(writer, coordinated=False)
    elif case == "other_org":
        repo(writer, org=OTHER_ORG)
    elif case == "other_name":
        repo(writer, name="dfxswiss/agent-other")
    elif case != "none":
        repo(writer)
    double = Writer(
        acting=case != "no_writer",
        permits=case != "out_of_scope",
        outcome="refused:http_403" if case == "refused" else machine.DONE_WRITE,
        read_outcome="refused:http_404" if case == "read_refused" else None,
    )
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {outcome: 1}, case
    assert len(double.reads) == (1 if case in ("refused", "read_refused") else 0)
    assert len(double.texts) == (1 if case == "refused" else 0)
    assert len(pending) == (1 if case == "no_writer" else 0)  # only a decision drops the note


# ------------------------------------------------------------------------------------------------- retries


def test_a_note_of_an_account_github_did_not_answer_for_stays(writer: Connection, pool: Pool) -> None:
    """ADR-2842: the scope is known but does not decide on the repository yet; before, the note was dropped as
    `refused:not_found` and the pull request never got its line."""
    repo(writer)
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    double = Writer(permits=False, decides=False)
    assert run(pool, pending, double) == {"held:scope_unknown": 1}
    assert (len(pending), double.reads) == (1, [])
    later = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, Writer(), later) == {page_link.WRITTEN: 1}


@pytest.mark.parametrize("at", ["read", "write"])
@pytest.mark.parametrize("outcome", ["held:http_429", "held:throttled", "held:no_provider", "unclear:timeout"])
def test_a_request_without_a_decision_is_tried_again_with_a_fresh_read(
    writer: Connection, pool: Pool, outcome: str, at: str
) -> None:
    """GitHub's rate limit, the provider's rate guard, no provider, or an answer lost on the way decide nothing: the
    note stays and is judged again after `SETTLE_SECONDS`, then after twice as long - each time with a fresh read, so a
    person's edit in between is the text that gets the line."""
    repo(writer)
    pending = fresh()
    double = Writer(read_outcome=outcome) if at == "read" else Writer(outcome=outcome)
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {outcome: 1}
    assert len(pending) == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS - 1)) == {}
    double.current[12] = "EN:\nA person's edit in between."
    double.read_outcome, double.outcome = None, machine.DONE_WRITE
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.WRITTEN: 1}
    assert len(double.reads) == 2  # a fresh read on the retry
    assert double.texts[-1][1] == f"{LINE}\n\nEN:\nA person's edit in between."
    assert len(pending) == 0


@pytest.mark.parametrize("at", ["read", "write"])
def test_a_note_never_decided_is_given_up_after_its_attempts(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    monkeypatch.setattr(page_link, "RETRY_MAX", 2)
    repo(writer)
    pending = fresh()
    double = Writer(read_outcome="unclear:timeout") if at == "read" else Writer(outcome="unclear:timeout")
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {"unclear:timeout": 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.GIVEN_UP: 1}
    assert len(pending) == 0
    assert pending.room() == page_link.PENDING_MAX  # given up: its room is free again
    assert len(double.reads) == 2


def test_a_newer_delivery_replaces_a_kept_note(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer(outcome="held:http_429")
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {"held:http_429": 1}
    assert pending.note("pull_request", payload("edited", f"{LINE}\n\nEN:\nNewer."), 6, LATER)
    double.outcome = machine.DONE_WRITE
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.PRESENT: 1}


def test_only_a_decision_drops_a_note() -> None:
    for outcome in (
        page_link.WRITTEN,
        page_link.PRESENT,
        page_link.CLOSED,
        page_link.NOT_COORDINATED,
        "refused:not_found",
        "refused:http_422",
    ):
        assert not page_link.kept(outcome), outcome
    for outcome in (page_link.NO_WRITER, page_link.FAILED, "held:http_429", "held:throttled", "unclear:http_502"):
        assert page_link.kept(outcome), outcome


def test_a_failure_of_one_pull_request_is_counted_and_the_pass_goes_on(writer: Connection, pool: Pool) -> None:
    class Broken(Writer):
        def read(self, target: Target) -> tuple[str | None, str]:
            raise RuntimeError("x")

    repo(writer)
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    pending.note("pull_request", payload(number=13), 6, NOW)
    assert run(pool, pending, Broken()) == {page_link.FAILED: 2}
    assert len(pending) == 2  # a failure decides nothing: both are judged again


def test_a_writer_that_goes_away_within_the_pass_keeps_the_note(writer: Connection, pool: Pool) -> None:
    class Leaving(Writer):
        asked = 0

        def available(self) -> bool:
            self.asked += 1
            return self.asked == 1  # ready at the pass's start, gone when the pull request is judged

    repo(writer)
    pending, double = fresh(), Leaving()
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.NO_WRITER: 1}
    assert (double.reads, double.texts) == ([], [])
    assert len(pending) == 1


def test_a_pass_without_a_writer_and_without_notes_counts_nothing(pool: Pool) -> None:
    assert run(pool, fresh(), Writer(acting=False)) == {}


def test_a_newer_delivery_noted_while_its_pull_request_is_judged_is_kept_instead_of_the_retry(
    writer: Connection, pool: Pool
) -> None:
    """A delivery of the same pull request that the relay notes while the job reads it replaces the note the job could
    not decide (`Pending.keep`): the newer one is judged next, without a spent try."""
    repo(writer)
    pending = fresh()

    class Busy(Writer):
        def read(self, target: Target) -> tuple[str | None, str]:
            self.reads.append(target)
            assert pending.note("pull_request", payload("edited", "EN:\nNewer."), 6, LATER)
            return "held:http_429", ""

    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, Busy()) == {"held:http_429": 1}
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert [(found.seq, found.tries, found.body) for found in pending.due(settled)] == [(6, 0, "EN:\nNewer.")]


def test_the_bound_counts_a_pull_request_under_judgement_so_its_retry_never_overfills_it(
    writer: Connection, pool: Pool
) -> None:
    """`PENDING_MAX` 1: the relay notes pull request 13 while the request of pull request 12 runs, and 12's answer is
    unclear. Pull request 12 still holds its room, so 13 is left out for the bound and due for the sweep; 12 goes back
    into its own room; the room never drops below zero, and the sweep notes 13 once 12 is decided."""
    repo(writer)
    stored(writer, 6, payload(number=13), LATER)
    pending = page_link.Pending(limit=1)
    pending.switch(True)
    pending.started = True
    rooms: list[int] = []

    class Busy(Writer):
        def read(self, target: Target) -> tuple[str | None, str]:
            self.reads.append(target)
            rooms.append(pending.room())
            assert not pending.note("pull_request", payload(number=13), 6, LATER)  # left out for the bound
            rooms.append(pending.room())
            return "unclear:timeout", ""

    assert pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, Busy()) == {"unclear:timeout": 1}
    assert rooms == [0, 0]
    assert (pending.room(), len(pending), pending.left_out) == (0, 1, 1)
    assert (pending.sweep_from, pending.sweep_until) == (6, 6)  # the stated path: left out for the bound -> sweep
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    double = Writer()
    assert run(pool, pending, double, settled) == {page_link.WRITTEN: 1}  # the sweep waits for room, 12 is retried
    assert pending.room() == 1
    assert run(pool, pending, double, settled + timedelta(seconds=1)) == {"swept": 1}
    assert run(pool, pending, double, settled + timedelta(seconds=page_link.SETTLE_SECONDS + 1)) == {
        page_link.WRITTEN: 1
    }
    assert [target.number for target, _ in double.texts] == [12, 13]
    assert (pending.room(), pending.sweep_from) == (1, None)


def test_a_newer_delivery_of_a_pull_request_under_judgement_takes_no_more_room() -> None:
    pending = page_link.Pending(limit=1)
    pending.switch(True)
    assert pending.note("pull_request", payload(), 5, NOW)
    [taken] = pending.due(LATER)
    assert pending.room() == 0
    assert pending.note("pull_request", payload("edited", "EN:\nNewer."), 6, LATER)  # in the room 12 holds
    assert (pending.room(), pending.left_out) == (0, 0)
    assert pending.keep(taken, LATER)  # the newer delivery stays instead of the retry
    assert [(found.seq, found.tries) for found in pending.due(LATER + timedelta(seconds=10))] == [(6, 0)]
    assert pending.room() == 0
    pending.release(taken)
    assert pending.room() == 1


def test_a_note_whose_room_the_switch_dropped_is_not_kept() -> None:
    """The switch went off and on while a pull request was judged: its room is gone and another note took it, so the
    retry is not kept and the bound holds."""
    pending = page_link.Pending(limit=1)
    pending.switch(True)
    assert pending.note("pull_request", payload(), 5, NOW)
    [taken] = pending.due(LATER)
    pending.switch(False)
    pending.switch(True)
    assert pending.note("pull_request", payload(number=13), 6, LATER)
    assert pending.keep(taken, LATER)
    assert (len(pending), pending.room()) == (1, 0)


# ------------------------------------------------------------------------------------------------- noting


def test_the_settling_counts_from_the_moment_of_noting(writer: Connection, pool: Pool) -> None:
    """A relay that lags hands on a delivery that arrived long ago: it is not judged before it settled."""
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 5, NOW, received=NOW - timedelta(minutes=30))
    assert run(pool, pending, double, NOW) == {}
    assert len(pending) == 1
    # a newer delivery of the same pull request noted meanwhile replaces it
    pending.note("pull_request", payload("edited", f"{LINE}\n\nEN:\nOne."), 6, NOW + timedelta(seconds=1))
    assert run(pool, pending, double, LATER + timedelta(seconds=1)) == {page_link.PRESENT: 1}


def test_an_older_delivery_changes_nothing() -> None:
    pending = fresh()
    pending.note("pull_request", payload(), 6, NOW)
    assert not pending.note("pull_request", payload("edited", "x"), 5, NOW)
    assert pending.noting("pull_request", payload("synchronize"), 7, NOW) == page_link.NOT_WANTED
    full = page_link.Pending(limit=1)
    full.switch(True)
    assert full.note("pull_request", payload(), 5, NOW)
    assert full.note("pull_request", payload("edited", "y"), 6, NOW)  # replaces its own note at the bound
    assert (len(full), full.left_out) == (1, 0)


def test_the_judged_deliveries_are_remembered_up_to_their_bound_the_oldest_given_up_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(page_link, "JUDGED_MAX", 1)
    pending = fresh()
    assert pending.note("pull_request", payload(number=12), 5, NOW)
    assert pending.note("pull_request", payload(number=13), 6, NOW)
    assert [found.number for found in pending.due(LATER)] == [12, 13]
    assert not pending.note("pull_request", payload(number=13), 6, NOW)  # judged: never noted again
    assert pending.note("pull_request", payload(number=12), 5, NOW)  # given up for the bound: noted again


def test_an_outcome_code_is_lower_case_and_bounded() -> None:
    assert page_link._code("held", "") == "held:unknown"
    assert page_link._code("held", "Rate-Limited") == "held:rate_limited"
    assert page_link._code("held", "x" * 50) == "held:" + "x" * 40


def test_only_opened_and_edited_deliveries_of_a_pull_request_are_noted() -> None:
    found = page_link.noted_of("pull_request", payload(), 1, NOW)
    assert found == page_link.Noted(TYPED, 12, "EN:\nOne.", 1, NOW)
    assert page_link.noted_of("pull_request", payload(body=None), 1, NOW) == page_link.Noted(TYPED, 12, "", 1, NOW)
    spoiled: list[tuple[str, dict[str, Any]]] = [
        ("pull_request", payload("synchronize")),
        ("issues", payload()),
        ("pull_request", payload(number=0)),
        (
            "pull_request",
            {"action": "opened", "pull_request": {"number": 1, "body": 5}, "repository": {"full_name": REPO}},
        ),
        ("pull_request", {"action": "opened", "pull_request": {"number": 1}, "repository": {}}),
        ("pull_request", {"action": "opened", "pull_request": None, "repository": {"full_name": REPO}}),
        ("pull_request", {"action": "opened", "pull_request": {"number": 1}, "repository": None}),
        ("pull_request", {"action": "opened", "pull_request": {"number": "1"}, "repository": {"full_name": REPO}}),
        ("pull_request", {"action": "opened", "pull_request": {"number": 1}, "repository": {"full_name": "agent"}}),
    ]
    for event, delivery in spoiled:
        assert page_link.noted_of(event, delivery, 1, NOW) is None
    closed = page_link.noted_of("pull_request", payload("edited", state="closed"), 1, NOW)
    assert closed is not None
    assert closed.closed


# ------------------------------------------------------------------------------------------------- the sweep


def test_after_a_start_the_stored_deliveries_of_the_window_are_noted_again(writer: Connection, pool: Pool) -> None:
    repo(writer)
    before = NOW - page_link.SWEEP_WINDOW - page_link.WINDOW_MARGIN - timedelta(minutes=1)
    stored(writer, 1, payload(number=10), before, event="issues")  # before the window and its margin: the bound
    stored(writer, 2, payload(number=12), NOW - timedelta(minutes=30))
    stored(writer, 3, payload("edited", "EN:\nNewer.", number=12), NOW - timedelta(minutes=20))
    stored(writer, 4, payload("edited", f"{ORIGIN}/github/{REPO}/pull/13\n\nx", number=13), NOW - timedelta(minutes=10))
    stored(writer, 5, payload("synchronize", number=14), NOW - timedelta(minutes=5))
    stored(writer, 6, payload(number=15), NOW - timedelta(minutes=5), event="issues")
    pending, double = page_link.Pending(), Writer()
    pending.switch(True)
    assert run(pool, pending, double, NOW) == {"swept": 3}  # pull request 12 twice: its newer delivery replaced
    assert pending.sweep_from is None  # the window was read to its end
    assert run(pool, pending, double, LATER) == {page_link.WRITTEN: 1, page_link.PRESENT: 1}
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\n{CURRENT}")]
    assert run(pool, pending, double, LATER + timedelta(minutes=1)) == {}  # no second sweep


def test_a_sweep_reads_in_bounded_pages_and_goes_on_in_the_next_pass(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page_link, "SWEEP_PAGE", 2)
    monkeypatch.setattr(page_link, "SWEEP_PAGES", 1)
    repo(writer)
    for seq in range(1, 6):
        stored(writer, seq, payload(number=20 + seq), NOW - timedelta(minutes=10 - seq))
    pending = page_link.Pending()
    pending.switch(True)
    found = [run(pool, pending, Writer(), NOW).get("swept", 0) for _ in range(4)]
    assert found == [2, 2, 1, 0]
    assert len(pending) == 5


def test_a_note_left_out_for_the_bound_is_counted_and_noted_again_by_the_sweep(writer: Connection, pool: Pool) -> None:
    repo(writer)
    received = NOW - timedelta(minutes=3)
    stored(writer, 31, payload(number=31), received)
    stored(writer, 32, payload(number=32), received)
    pending, double = page_link.Pending(limit=1), Writer()
    pending.switch(True)
    pending.started = True
    assert pending.note("pull_request", payload(number=31), 31, NOW, received=received)
    assert not pending.note("pull_request", payload(number=32), 32, NOW, received=received)
    assert (pending.left_out, pending.sweep_from, pending.sweep_until) == (1, 32, 32)
    # the sweep waits while there is no room, then notes the left-out pull request without leaving one out itself
    assert run(pool, pending, double, NOW) == {}
    assert run(pool, pending, double, LATER) == {page_link.WRITTEN: 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=1)).get("swept") == 1
    assert pending.left_out == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS + 2))[page_link.WRITTEN] == 1
    assert sorted(target.number for target, _ in double.texts) == [31, 32]


def test_the_first_pass_sweeps_before_any_relay_pass_switched_the_notes_on(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job's first pass runs before the relay's: a fresh `PENDING`, switched off, is switched on by the job itself,
    and the start sweep notes the stored deliveries instead of going past them."""
    fresh_pending = page_link.Pending()
    monkeypatch.setattr(page_link, "PENDING", fresh_pending)
    assert not fresh_pending.on
    repo(writer)
    stored(writer, 51, payload(number=51), NOW - timedelta(minutes=5))
    context = SimpleNamespace(
        pool=pool,
        clock=lambda: NOW,
        config=SimpleNamespace(
            features=Switches("local", frozenset({PULL_PAGE_LINK})), public=SimpleNamespace(origin=ORIGIN)
        ),
    )
    # the job's writer has no provider here, so the noted delivery waits for it
    assert page_link.run_job(context) == {"swept": 1, page_link.WAITING: 1}
    assert len(fresh_pending) == 1
    assert fresh_pending.sweep_from is None  # the window was read to its end, with its delivery noted


def test_a_sweep_never_goes_past_a_row_it_could_not_note(writer: Connection, pool: Pool) -> None:
    """A row the switch or the bound kept out stays before the sweep's position: the next pass reads it again."""
    repo(writer)
    stored(writer, 61, payload(number=61), NOW - timedelta(minutes=5))
    pending = page_link.Pending()
    pending.switch(True)
    pending.started = True
    pending.sweep_from, pending.sweep_until = 60, 61
    pending.on = False  # switched off between the read and the note
    assert page_link.sweep(pool, NOW, pending) == 0
    assert pending.position == 59  # the rows before it only: row 61 is read again
    assert pending.sweep_from is not None
    pending.on = True
    assert page_link.sweep(pool, NOW, pending) == 1


def test_a_note_left_out_while_a_paused_sweep_waits_for_room_is_noted_afterwards(
    writer: Connection, pool: Pool
) -> None:
    repo(writer)
    stored(writer, 41, payload(number=41), NOW - timedelta(minutes=1))
    pending, double = page_link.Pending(limit=1), Writer()
    pending.switch(True)
    assert pending.note("pull_request", payload(number=41), 41, NOW, received=NOW - timedelta(minutes=1))
    assert run(pool, pending, double, NOW) == {}  # the start sweep begins and waits for room
    # the window: none received before it, so from the first `seq` to the newest stored delivery then
    assert (pending.sweep_from, pending.sweep_until) == (1, 41)
    arrived = NOW + timedelta(seconds=5)
    stored(writer, 42, payload(number=42), arrived)
    assert not pending.note("pull_request", payload(number=42), 42, arrived, received=arrived)
    assert (pending.left_out, pending.sweep_until) == (1, 42)  # the sweep under way reads up to it
    assert run(pool, pending, double, LATER) == {page_link.WRITTEN: 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=1)).get("swept") == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS + 2))[page_link.WRITTEN] == 1
    assert sorted(target.number for target, _ in double.texts) == [41, 42]
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS + 3)) == {}
    assert pending.sweep_from is None  # read to its end with room: nothing was left out after it began


def test_the_start_sweep_survives_a_writer_that_becomes_ready_later(writer: Connection, pool: Pool) -> None:
    """A start: the job's first pass sweeps the stored deliveries while the writer is not ready yet (the provider's
    first `dfx_app.verify` 20 s, the merge executor's scope 30 s after the start); nothing is lost."""
    repo(writer)
    stored(writer, 41, payload(number=41), NOW - timedelta(minutes=20))
    stored(writer, 42, payload("edited", "EN:\nTwo.", number=42), NOW - timedelta(minutes=10))
    pending, waiting = page_link.Pending(), Writer(acting=False)
    pending.switch(True)
    assert run(pool, pending, waiting, NOW) == {"swept": 2, page_link.WAITING: 2}
    assert run(pool, pending, Writer(known=False), LATER) == {page_link.WAITING: 2}
    double = Writer()
    assert run(pool, pending, double, LATER + timedelta(seconds=20)) == {page_link.WRITTEN: 2}
    assert sorted(target.number for target, _ in double.texts) == [41, 42]
    assert len(pending) == 0


def test_a_newer_copy_of_an_app_hook_is_never_noted(writer: Connection, owner: Connection, pool: Pool) -> None:
    """The one definition: an `app` hook's copy of a delivery is stored but never noted (the relay hands it to no
    reader), so the sweep does not note it either."""
    repo(writer)
    stored(writer, 100, payload(number=31), NOW - timedelta(minutes=1), hook=app_hook(owner))
    pending = page_link.Pending()
    pending.switch(True)
    assert run(pool, pending, Writer(), NOW) == {}
    assert len(pending) == 0


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b"[" * 100000])
def test_a_stored_body_that_is_no_json_object_is_gone_past_and_never_noted(
    writer: Connection, pool: Pool, raw: bytes
) -> None:
    stored(writer, 1, payload(), NOW - timedelta(minutes=1), raw=raw)
    pending = fresh()
    pending.sweep_from, pending.sweep_until = 1, 1
    assert page_link.sweep(pool, NOW, pending) == 0
    assert len(pending) == 0
    assert where(pending)[0] is None  # read to its end: the row does not hold the sweep
    assert page_link._payload(raw) is None


def test_a_start_without_a_delivery_it_notes_sweeps_nothing(writer: Connection, pool: Pool) -> None:
    pending = page_link.Pending()
    pending.switch(True)
    assert page_link.sweep(pool, NOW, pending) == 0  # nothing stored at all
    assert (pending.started, pending.sweep_from) == (True, None)
    stored(writer, 1, payload(), NOW - page_link.SWEEP_WINDOW - timedelta(minutes=1), event="issues")
    pending.switch(False)
    pending.switch(True)
    assert page_link.sweep(pool, NOW, pending) == 0  # only a delivery the job does not note: read and gone past
    assert (pending.started, pending.sweep_from, len(pending)) == (True, None, 0)


def test_a_start_sweep_whose_window_failed_reads_the_window_again_in_the_next_pass(
    writer: Connection, pool: Pool
) -> None:
    """The connection, the statement or the commit of `WINDOW` fails: the start is not marked swept, so the next pass
    reads `WINDOW` again and notes the deliveries of the window."""
    repo(writer)
    stored(writer, 1, payload(), NOW - timedelta(minutes=5))
    pending = page_link.Pending()
    pending.switch(True)

    def lost() -> None:
        raise psycopg.OperationalError("the connection was lost")

    failing = Hooked(writer, page_link.WINDOW, lost)
    with pytest.raises(psycopg.OperationalError):
        page_link.sweep(failing, NOW, pending)
    assert failing.called
    assert (pending.started, pending.sweep_from, pending.sweep_until) == (False, None, None)
    assert run(pool, pending, Writer(), NOW) == {"swept": 1}
    assert (pending.started, pending.sweep_from, len(pending)) == (True, None, 1)


class Rowless(Pool):
    """The pool of the job whose connection answers `WINDOW` without a row (`fetchone()` None)."""

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        yield self

    def transaction(self) -> Any:
        return self._connection.transaction()

    def execute(self, sql: str, params: Any = None) -> Any:
        assert sql == page_link.WINDOW
        return SimpleNamespace(fetchone=lambda: None)


def test_a_window_answered_without_its_row_leaves_the_start_due(writer: Connection, pool: Pool) -> None:
    repo(writer)
    stored(writer, 1, payload(), NOW - timedelta(minutes=5))
    pending = page_link.Pending()
    pending.switch(True)
    assert page_link.sweep(Rowless(writer), NOW, pending) == 0
    assert (pending.started, pending.sweep_from, pending.sweep_until) == (False, None, None)
    assert run(pool, pending, Writer(), NOW) == {"swept": 1}  # the next pass reads the window again
    assert (pending.started, len(pending)) == (True, 1)


@pytest.mark.parametrize("order", ["tie", "reversed"])
def test_the_start_window_notes_a_delivery_whose_seq_is_below_the_earliest_received_one(
    writer: Connection, pool: Pool, order: str
) -> None:
    """`store.store_raw` takes `seq` under `RAW_LOCK` after the route read its clock: two deliveries of the window may
    arrive at the same moment (`tie`), or the one with the lower `seq` later (`reversed`). The window's bound comes
    from the deliveries received before it, so the lower `seq` is noted in both cases."""
    repo(writer)
    stored(writer, 3, payload(), NOW - page_link.SWEEP_WINDOW - page_link.WINDOW_MARGIN - timedelta(minutes=1))
    late = NOW - timedelta(minutes=10)
    stored(writer, 10, payload(number=10), late if order == "tie" else late + timedelta(minutes=1))
    stored(writer, 11, payload(number=11), late)
    pending = page_link.Pending()
    pending.switch(True)
    assert page_link.sweep(pool, NOW, pending) == 3  # the bound's own delivery is read again with the window
    assert pending.sweep_from is None  # read to its end
    assert sorted(found.seq for found in pending.due(LATER)) == [3, 10, 11]


def test_a_note_left_out_before_the_first_sweep_widens_the_start_window(writer: Connection, pool: Pool) -> None:
    before = NOW - page_link.SWEEP_WINDOW - page_link.WINDOW_MARGIN - timedelta(minutes=1)
    for seq, received in ((40, before), (41, NOW - timedelta(minutes=4)), (42, NOW - timedelta(minutes=3))):
        stored(writer, seq, payload(number=seq), received)
    pending = page_link.Pending(limit=1)
    pending.switch(True)
    assert pending.note("pull_request", payload(number=41), 41, NOW)
    assert not pending.note("pull_request", payload(number=42), 42, NOW)
    assert (pending.sweep_from, pending.sweep_until) == (42, 42)
    assert page_link.sweep(pool, NOW, pending) == 0  # no room yet
    assert (pending.sweep_from, pending.sweep_until, pending.position) == (40, 42, None)


def test_a_note_left_out_before_the_sweeps_position_while_a_page_is_read_sends_the_sweep_back(
    writer: Connection,
) -> None:
    """The relay leaves a note out for the bound while the sweep reads its page, with a `seq` the sweep went past
    already: the sweep does not move its position past the page and reads again from that note's `seq`."""
    stored(writer, 3, payload(number=92), NOW - timedelta(minutes=3))
    stored(writer, 7, payload(number=71), NOW - timedelta(minutes=2))
    stored(writer, 8, payload(number=72), NOW - timedelta(minutes=1))
    pending = page_link.Pending(limit=2)
    pending.switch(True)
    pending.started = True
    assert pending.note("pull_request", payload(number=90), 1, NOW)
    pending.sweep_from, pending.sweep_until, pending.position = 5, 8, 6

    def during() -> None:
        assert pending.note("pull_request", payload(number=91), 2, NOW)  # the bound is reached
        assert not pending.note("pull_request", payload(number=92), 3, NOW)  # left out, before the position

    hooked = Hooked(writer, page_link.SWEEP, during)
    assert page_link.sweep(hooked, NOW, pending) == 0
    assert hooked.called
    assert where(pending) == (3, 8, None)
    assert [found.number for found in decided(pending, LATER)] == [90, 91]  # room again
    assert page_link.sweep(Pool(writer), LATER, pending) == 2
    assert sorted(found.number for found in pending.due(LATER + timedelta(minutes=1))) == [71, 92]


def test_a_note_left_out_after_the_sweeps_end_while_a_page_is_read_extends_the_sweep(writer: Connection) -> None:
    """The relay leaves a note out for the bound while the sweep reads its last page, with a `seq` after the sweep's
    end: the sweep is not finished, it reads on to that note's `seq`."""
    many(writer, 0, 2)
    stored(writer, 13, payload(number=83), NOW - timedelta(minutes=1))
    pending = page_link.Pending(limit=2)
    pending.switch(True)
    pending.started = True
    pending.sweep_from, pending.sweep_until = 1, 2

    def during() -> None:
        assert pending.note("pull_request", payload(number=81), 11, NOW)
        assert pending.note("pull_request", payload(number=82), 12, NOW)  # the bound is reached
        assert not pending.note("pull_request", payload(number=83), 13, NOW)  # left out, after the end

    hooked = Hooked(writer, page_link.SWEEP, during)
    assert page_link.sweep(hooked, NOW, pending) == 0
    assert hooked.called
    assert where(pending) == (1, 13, 2)
    assert [found.number for found in decided(pending, LATER)] == [81, 82]  # room again
    assert page_link.sweep(Pool(writer), LATER, pending) == 1
    assert where(pending)[0] is None  # read to its new end
    assert [found.number for found in pending.due(LATER + timedelta(minutes=1))] == [83]


def scans(writer: Connection, sql: str, params: Any) -> list[tuple[str, int]]:
    """The scans of `hub.github_delivery_raw` in the executed plan of `sql` (`EXPLAIN ANALYZE`): the index each reads
    and the rows it read - the rows it returned and the rows a filter removed, times its loops. The few rows of a test
    are never analyzed, so the planner may take a scan of the whole table or a bitmap with a sort for as cheap as the
    index read in its order: both are off here."""
    for setting in ("enable_seqscan", "enable_bitmapscan"):
        writer.execute(f"SET {setting} = off")
    row = writer.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params).fetchone()
    assert row is not None
    plan = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    found: list[tuple[str, int]] = []

    def walk(node: dict[str, Any]) -> None:
        if node.get("Relation Name") == "github_delivery_raw":
            read = (int(node["Actual Rows"]) + int(node.get("Rows Removed by Filter", 0))) * int(node["Actual Loops"])
            found.append((str(node.get("Index Name", node["Node Type"])), read))
        for child in node.get("Plans", []):
            walk(child)

    walk(plan[0]["Plan"])
    return found


def many(writer: Connection, after: int, count: int) -> None:
    """`count` stored deliveries after `after` the job never notes (another event), as a busy hub stores them."""
    for seq in range(after + 1, after + count + 1):
        stored(writer, seq, payload(number=seq), NOW, event="issues")


def test_the_sweep_statement_scans_at_most_its_page_whatever_the_table_holds(writer: Connection) -> None:
    """The page bounds the rows scanned, not only the rows noted - 200 stored rows the job never notes, a page of 20
    reads 20 rows of the primary key and no more."""
    many(writer, 200, 200)
    params = {"after": 200, "until": 400, "kinds": ["owner"], "limit": 20}
    assert [(index, read <= 20) for index, read in scans(writer, page_link.SWEEP, params)] == [
        ("github_delivery_raw_pkey", True)
    ]
    rows = writer.execute(page_link.SWEEP, params).fetchall()
    assert [seq for seq, _ in rows] == list(range(201, 221))
    assert all(body is None for _, body in rows)  # none the job notes: no body is fetched


def test_the_window_statement_reads_at_most_its_limit_of_the_received_index_and_one_row_of_the_key(
    writer: Connection,
) -> None:
    """200 deliveries before the window and 100 in it: `WINDOW` reads `WINDOW_LIMIT` rows of the index
    `github_delivery_raw_received`, backwards from the window's start less its margin, and one of the primary key."""
    before = NOW - page_link.SWEEP_WINDOW - page_link.WINDOW_MARGIN
    for seq in range(1, 201):
        stored(writer, seq, payload(number=seq), before - timedelta(seconds=201 - seq), event="issues")
    many(writer, 200, 100)
    params = {"before": before, "limit": page_link.WINDOW_LIMIT}
    found = scans(writer, page_link.WINDOW, params)
    assert sorted(found) == [("github_delivery_raw_pkey", 1), ("github_delivery_raw_received", page_link.WINDOW_LIMIT)]
    row = writer.execute(page_link.WINDOW, params).fetchone()
    assert row == (201 - page_link.WINDOW_LIMIT, 300)  # the lowest `seq` of the latest `WINDOW_LIMIT` before it
    assert writer.execute(page_link.WINDOW, {"before": NOW - timedelta(days=1), "limit": 50}).fetchone() == (None, 300)


def test_the_coordinated_statement_reads_by_the_listed_name(writer: Connection) -> None:
    writer.execute("SET enable_seqscan = off")
    plan = json.dumps(writer.execute("EXPLAIN (FORMAT JSON) " + page_link.COORDINATED, ([ORG], TYPED)).fetchone())
    assert "core_repo_listed_name" in plan


# ------------------------------------------------------------------------------------------------- the switch


def test_off_nothing_is_noted_read_or_written_and_the_pass_drops_what_was_noted(pool: Pool) -> None:
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 5, NOW)
    assert page_link.run_pass(pool, LATER, double, on=False, origin=ORIGIN, pending=pending) == {}
    assert len(pending) == 0
    assert (double.reads, double.texts) == ([], [])
    assert not pending.note("pull_request", payload(), 6, NOW)  # switched off: nothing is noted
    assert page_link.run_pass(pool, LATER, double, on=False, origin=ORIGIN, pending=pending) == {}


def test_the_job_is_registered_and_reads_the_switch_and_the_public_address(pool: Pool) -> None:
    assert ("pulls.page_link", page_link.INTERVAL_SECONDS) in [(job.name, job.interval_seconds) for job in jobs.JOBS]
    pending = page_link.PENDING
    pending.switch(True)
    pending.note("pull_request", payload(), 5, NOW)
    context = SimpleNamespace(
        pool=pool,
        clock=lambda: LATER,
        config=SimpleNamespace(features=Switches("local"), public=SimpleNamespace(origin=ORIGIN)),
    )
    assert page_link.run_job(context, clock=lambda: LATER) == {}
    assert len(pending) == 0  # off: dropped
    context.config.features = Switches("local", frozenset({PULL_PAGE_LINK}))
    pending.switch(True)
    pending.started = True
    pending.note("pull_request", payload(), 5, NOW)
    assert page_link.run_job(context) == {page_link.WAITING: 1}  # no provider in the tests: the note waits
    assert len(pending) == 1
    pending.switch(False)


def test_the_relay_notes_a_delivery_only_while_the_switch_is_on() -> None:
    delivery = SimpleNamespace(event="pull_request", seq=9, received_at=NOW - timedelta(minutes=1), kind="owner")
    on = SimpleNamespace(config=SimpleNamespace(features=Switches("local", frozenset({PULL_PAGE_LINK}))))
    relay._page_switch(on)
    relay._note(delivery, payload(), NOW)  # type: ignore[arg-type]
    assert len(page_link.PENDING) == 1
    app = SimpleNamespace(event="pull_request", seq=10, received_at=NOW, kind="app")
    relay._note(app, payload(number=13), NOW)  # type: ignore[arg-type]  # an `app` hook's copy: never noted
    assert len(page_link.PENDING) == 1
    relay._page_switch(SimpleNamespace())  # a context without switches: off
    assert len(page_link.PENDING) == 0
    relay._note(delivery, payload(), NOW)  # type: ignore[arg-type]
    assert len(page_link.PENDING) == 0
    relay._page_switch(on)
    relay._note(delivery, None, NOW)  # type: ignore[arg-type]  # a failure never reaches the step
    relay._page_switch(SimpleNamespace())


def test_the_relay_notes_a_delivery_where_it_hands_it_to_the_pull_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """`webhooks.relay._hand_on` notes a delivery it hands to the pull reader, and not the copy of an `app` hook it
    hands to nobody; the feed and the hand-off themselves are doubles here."""
    pending = fresh()
    monkeypatch.setattr(page_link, "PENDING", pending)
    monkeypatch.setattr(relay, "_arrival", lambda stored, found: None)
    monkeypatch.setattr(deliveries, "extract", lambda event, found: None)
    monkeypatch.setattr(store, "record", lambda *args: 7)
    monkeypatch.setattr(store, "count", lambda *args: None)
    forwarded: list[bool] = []
    later = NOW + timedelta(seconds=8)

    def hand_off_safely(*args: object, count_contained: bool, received: object) -> list[object]:
        forwarded.append(count_contained)
        assert (args[-1], received) == (later, NOW)  # when the hub received it, never when it is relayed
        return []

    monkeypatch.setattr(handoff, "hand_off_safely", hand_off_safely)
    owner_row = store.Stored(9, "d-9", uuid4(), "pull_request", json.dumps(payload()).encode(), NOW, store.OWNER)
    assert relay._hand_on(None, owner_row, later) == (True, [], None)
    assert len(pending) == 1
    assert forwarded == [False]  # the switch `task_todos` reaches the hand-off as it was given, off by default
    app_body = json.dumps(payload(number=13)).encode()
    app_row = store.Stored(10, "d-10", uuid4(), "pull_request", app_body, NOW, store.APP)
    assert relay._hand_on(None, app_row, NOW) == (True, [], None)
    assert len(pending) == 1


def test_the_kinds_the_job_notes_follow_the_relays_hand_off(monkeypatch: pytest.MonkeyPatch) -> None:
    assert page_link.noted_kinds() == [store.OWNER]
    monkeypatch.setattr(relay, "APP_HOOK_HANDOFF", True)
    assert page_link.noted_kinds() == [store.OWNER, store.APP]


def test_each_relay_pass_takes_the_switch_of_the_page_line(pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    pending = page_link.Pending()
    monkeypatch.setattr(page_link, "PENDING", pending)
    monkeypatch.setattr(relay, "_echo", lambda stage, call: None)
    counted: list[bool] = []

    def relay_one(connection: object, now: object, *, count_contained: bool) -> relay.Idle:
        counted.append(count_contained)
        return relay.Idle(0)

    monkeypatch.setattr(relay, "relay_one", relay_one)
    context = SimpleNamespace(
        pool=pool, clock=lambda: NOW, config=SimpleNamespace(features=Switches("local", frozenset({PULL_PAGE_LINK})))
    )
    on: list[bool] = []
    assert relay.drain(context) == 0
    on.append(pending.on)
    context.config.features = Switches("local")
    assert relay.drain(context) == 0
    on.append(pending.on)
    assert on == [True, False]
    context.config.features = Switches("local", frozenset({TASK_TODOS}))
    assert relay.drain(context) == 0
    # `task_todos` reaches each pass's step as the pass read it: off in the first two sets of switches, on in the third
    assert counted == [False, False, True]


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "EN:\nOne.",
        f"{LINE}\n\nEN:\nOne.",
        f"{LINE}\r\n{LINE}\n\nx",
        "\nx",
        f"x\n{LINE}",
        f"{LINE} \n",
        f"{LINE}\n\n{LINE}\n\nx",
        f"\n\n{LINE}\nx",
    ],
)
def test_the_twins_of_the_device_put_the_line_first_alike(body: str | None) -> None:
    assert page_link.put_first(body, LINE) == pull_page.put_first(body, LINE)
    assert page_link.first(body, LINE) == pull_page.first(body, LINE)


# ------------------------------------------------------------------------------------------------- the writer


class Source:
    """A provider double of `TextWriter`: its scoped client answers a read with `status` and the pull request (`state`,
    `body`) or with `data` when given, and a write with `status`, or the provider refuses with `error`."""

    def __init__(
        self,
        status: int = 200,
        *,
        error: DfxAppError | None = None,
        at: str = "request",
        state: str = "open",
        body: Any = "EN:\nNow.",
        data: Any = None,
    ) -> None:
        self.status, self.error, self.at, self.state = status, error, at, state
        self.body, self.data = body, data
        self.sent: list[tuple[str, str, Any]] = []

    def role(self, name: str) -> Any:
        assert name == "coordinator"
        return self

    def client(self, operation: str, name: str, *, tenant: str) -> Any:
        assert operation == page_link.OPERATION
        if self.error is not None and self.at == "client":
            raise self.error
        return self

    def request(self, method: str, path: str, *, json: Any = None) -> Any:
        if self.error is not None and self.at == "request":
            raise self.error
        self.sent.append((method, path, json))
        data = {"number": 12, "state": self.state, "body": self.body} if method == "GET" else {"number": 12}
        return SimpleNamespace(status=self.status, data=data if self.data is None else self.data)


ERRORS = [
    (Source(error=DfxAppError("timeout")), "unclear:timeout"),
    (Source(error=DfxAppError("rate_limited", 429)), "held:http_429"),
    (Source(error=DfxAppError("rate_limited", 403)), "held:http_403"),
    (Source(error=DfxAppError("throttled")), "held:throttled"),
    (Source(error=DfxAppError("unauthorized", 401)), "held:unauthorized"),
    (Source(error=DfxAppError("not_granted", 422), at="client"), "held:not_granted"),
    (None, "held:no_provider"),
]


@pytest.mark.parametrize(
    ("source", "outcome"),
    [
        (Source(), None),
        (Source(state="closed"), page_link.CLOSED),
        (Source(404), "refused:http_404"),
        (Source(502), "unclear:http_502"),
        (Source(data=["not", "a", "pull", "request"]), "unclear:http_502"),
        (Source(data={"number": 12, "state": "open"}), "unclear:invalid_answer"),
        (Source(body=5), "unclear:invalid_answer"),
        (Source(data={"number": 12, "body": "EN:\nNow."}), "unclear:invalid_answer"),
        (Source(state="merged"), "unclear:invalid_answer"),
        *ERRORS,
    ],
)
def test_the_text_writer_reads_the_pull_request_once(source: Source | None, outcome: str | None) -> None:
    text_writer = page_link.TextWriter(source=lambda: source)  # type: ignore[arg-type,return-value]
    failure, text = text_writer.read(Target(repo=REPO, number=12, org=ORG))
    assert failure == outcome
    assert text == ("EN:\nNow." if outcome is None else "")
    if source is not None and source.error is None:
        assert source.sent == [("GET", f"/repos/{REPO}/pulls/12", None)]


class Reading(page_link.TextWriter):
    """The job's `TextWriter` over a provider double (`Source`), acting for `ORG` with its scope known."""

    def available(self) -> bool:
        return True

    def known(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({ORG})

    def permission(self, org: str, repo: str) -> bool | None:
        return True


@pytest.mark.parametrize(
    "data",
    [
        {"number": 12, "state": "open"},  # no body
        {"number": 12, "state": "open", "body": 5},
        {"number": 12, "state": "open", "body": ["EN:\nNow."]},
        {"number": 12, "body": "EN:\nNow."},  # no state
        {"number": 12, "state": None, "body": "EN:\nNow."},
        {"number": 12, "state": "merged", "body": "EN:\nNow."},  # an unknown state
    ],
)
def test_a_read_without_an_explicit_state_and_text_writes_nothing_and_keeps_the_note(
    writer: Connection, pool: Pool, data: dict[str, Any]
) -> None:
    """Through the judgement: an answer `200` that names no state `open` or `closed`, or names it open without a field
    `body` that is a text or null, is no usable answer - no `PATCH`, the note stays and is judged again."""
    repo(writer)
    source = Source(data=data)
    text_writer = Reading(source=lambda: source)  # type: ignore[arg-type,return-value]
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    assert page_link.run_pass(pool, LATER, text_writer, on=True, origin=ORIGIN, pending=pending) == {
        "unclear:invalid_answer": 1
    }
    assert source.sent == [("GET", f"/repos/{REPO}/pulls/12", None)]  # no PATCH
    assert len(pending) == 1
    noted = page_link.Noted(TYPED, 12, "EN:\nOne.", 5, NOW)
    assert page_link.judge(pool, noted, text_writer, ORIGIN) == "unclear:invalid_answer"
    assert [method for method, _, _ in source.sent] == ["GET", "GET"]


def test_the_text_writer_reads_an_empty_description_as_an_empty_text() -> None:
    """GitHub answers `"body": null` for a pull request without a description: an empty text, which gets the line."""
    text_writer = page_link.TextWriter(source=lambda: Source(body=None))  # type: ignore[arg-type,return-value]
    assert text_writer.read(Target(repo=REPO, number=12, org=ORG)) == (None, "")
    assert page_link.put_first("", LINE) == LINE


@pytest.mark.parametrize(
    ("source", "outcome"),
    [(Source(), machine.DONE_WRITE), (Source(422), "refused:http_422"), (Source(502), "unclear:http_502"), *ERRORS],
)
def test_the_text_writer_sends_one_patch_of_the_body(source: Source | None, outcome: str) -> None:
    text_writer = page_link.TextWriter(source=lambda: source)  # type: ignore[arg-type,return-value]
    assert text_writer.text(Target(repo=REPO, number=12, org=ORG), "x") == outcome
    if outcome == machine.DONE_WRITE and source is not None:
        assert source.sent == [("PATCH", f"/repos/{REPO}/pulls/12", {"body": "x"})]


def test_the_operation_pull_text_reads_and_writes_only_the_body_of_one_pull_request() -> None:
    operation = identity.load().operations["pull.text"]
    assert (operation.role, dict(operation.permissions)) == (
        "coordinator",
        {"metadata": "read", "pull_requests": "write"},
    )
    app = SimpleNamespace(approval_names=frozenset())
    client = ScopedClient(app, operation, REPO, None, None)  # type: ignore[arg-type]
    client._check_write("PATCH", "pulls/12", {"body": "x"})
    for method, rest, body in (
        ("PATCH", "pulls/12", {"body": "x", "state": "closed"}),
        ("PATCH", "pulls/12", {"state": "closed"}),
        ("PATCH", "pulls/12", {"body": 5}),
        ("PATCH", "pulls/12", None),
    ):
        with pytest.raises(DfxAppError, match="body_refused"):
            client._check_write(method, rest, body)
    for method, rest in (("PUT", "pulls/12/merge"), ("PATCH", "issues/12"), ("POST", "pulls/12")):
        with pytest.raises(DfxAppError, match="path_refused"):
            client._check_write(method, rest, {"body": "x"})
