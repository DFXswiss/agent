"""U-HUB-pulls (PR-2319): the job `pulls.page_link` (`agent_hub.pulls.page_link`) puts the address of a pull request's
page first in the text of a pull request opened or edited on GitHub itself, on a real PostgreSQL: the repositories are
rows of `hub.core_repo` and the stored deliveries rows of `hub.github_delivery_raw`; only the GitHub writer is a double.
The text comes from the delivery, never from a read; one write when the line is not first, none when it is; the job's
own echo is never noted, so a person's edit that crossed its write is brought back, also one whose text carries the
line already (a crossing update within its window, measured with GitHub's `updated_at`, also across a start of the
process); the settling counts from the
moment of noting; a start of the process and a note left out for the bound are covered by the sweep of the stored
deliveries; nothing while the switch `pull_page_link` is off; the write path of the coordination executor with the
operation `pull.text`, which sends exactly the field `body`."""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import Target
from agent_hub.dfx_app import identity
from agent_hub.dfx_app.provider import DfxAppError, ScopedClient
from agent_hub.features import PULL_PAGE_LINK, Switches
from agent_hub.pulls import jobs, page_link
from agent_hub.webhooks import relay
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
    number: int = 12,
    name: str = TYPED,
    sender: str = "a-person",
    updated: datetime | None = NOW,
) -> dict[str, Any]:
    """A `pull_request` delivery as GitHub sends it; `updated` is the pull request's `updated_at` (GitHub's time)."""
    pull: dict[str, Any] = {"number": number, "body": body}
    if updated is not None:
        pull["updated_at"] = updated.isoformat().replace("+00:00", "Z")
    return {
        "action": action,
        "pull_request": pull,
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
) -> None:
    """A stored delivery (`hub.github_delivery_raw`), of an `owner` hook unless `hook` names another."""
    body = json.dumps(found).encode()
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
    """The coordination writer double: acting for `ORG`, its scope known; records each text."""

    def __init__(
        self, *, acting: bool = True, permits: bool = True, outcome: str = machine.DONE_WRITE, known: bool = True
    ) -> None:
        self.acting, self._permits, self.outcome, self.scope_known = acting, permits, outcome, known
        self.texts: list[tuple[Target, str]] = []

    def available(self) -> bool:
        return self.acting

    def known(self) -> bool:
        return self.scope_known

    def organizations(self) -> frozenset[str]:
        return frozenset({ORG}) if self.acting else frozenset()

    def permits(self, org: str, name: str) -> bool:
        return self._permits

    def text(self, target: Target, body: str) -> str:
        self.texts.append((target, body))
        return self.outcome


def fresh() -> page_link.Pending:
    """A pending set of a process that swept already (no stored delivery is noted again by surprise)."""
    pending = page_link.Pending()
    pending.switch(True)
    pending.started = True
    return pending


def run(pool: Pool, pending: page_link.Pending, writer: Writer, now: datetime = LATER) -> dict[str, int]:
    return page_link.run_pass(pool, now, writer, on=True, origin=ORIGIN, pending=pending)


# ------------------------------------------------------------------------------------------------- one write


def test_an_opened_pull_request_without_the_line_gets_it_in_one_write(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    # the repository as the hub keeps it, whatever case the payload names
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\nEN:\nOne.")]
    assert len(pending) == 0


def test_an_edit_whose_first_line_is_the_address_writes_nothing(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload("edited", f"{LINE}\n\nEN:\nOne."), 6, NOW)
    assert run(pool, pending, double) == {page_link.PRESENT: 1}
    assert double.texts == []


def test_an_edit_without_the_line_gets_it_back(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload("edited", "EN:\nChanged."), 7, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    assert double.texts[0][1] == f"{LINE}\n\nEN:\nChanged."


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
    ],
)
def test_nothing_is_written_outside_the_coordinated_repositories_or_without_the_writer(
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
    )
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {outcome: 1}, case
    assert len(double.texts) == (1 if case == "refused" else 0)
    assert len(pending) == (1 if case == "no_writer" else 0)  # only a decision drops the note


# ------------------------------------------------------------------------------------------------- the race


def test_the_jobs_own_echo_is_not_noted_and_a_crossing_edit_of_a_person_is_brought_back(
    writer: Connection, pool: Pool
) -> None:
    """Review 1 of #2279: the job writes the line into the opened text; a person edits at the same moment; the
    delivery of the person's edit (seq 7) arrives before the echo of the job's write (seq 8). The echo is left out, so
    the person's delivery stays noted, and the next pass puts the line first in the person's text. Both are stored, as
    the hub stores every delivery: the echo, newer than the person's, is no newer delivery for the check before the
    write either (`newer`, `Pending.is_echo`, Review 1 of fc5147b)."""
    repo(writer)
    pending, double = fresh(), Writer()
    stored(writer, 5, payload(), NOW)
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    written = double.texts[0][1]
    person = payload("edited", "EN:\nThe person's text.")
    echo = payload("edited", written, sender=page_link.own_login())
    stored(writer, 7, person, LATER)
    stored(writer, 8, echo, LATER)
    assert pending.note("pull_request", person, 7, LATER)
    assert pending.echoes == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.WRITTEN: 1}
    assert double.texts[1][1] == f"{LINE}\n\nEN:\nThe person's text."


def test_a_delivery_of_the_app_with_another_text_is_noted(writer: Connection, pool: Pool) -> None:
    """A session's change through the company App is no echo of the job: noted and judged as any other."""
    repo(writer)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 5, NOW)
    run(pool, pending, double)
    assert pending.note("pull_request", payload("edited", "EN:\nA session.", sender=page_link.own_login()), 8, LATER)
    # the echo of a write that was refused is no echo: nothing was written
    refused = Writer(outcome="refused:http_403")
    pending.note("pull_request", payload(number=13), 9, NOW)
    page_link.judge(pool, pending.due(LATER)[0], refused, ORIGIN, pending)
    text = refused.texts[0][1] if refused.texts else ""
    assert pending.note("pull_request", payload("edited", text, number=13, sender=page_link.own_login()), 10, LATER)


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


# ------------------------------------------------------------------------------------------------- the sweep


def test_after_a_start_the_stored_deliveries_of_the_window_are_noted_again(writer: Connection, pool: Pool) -> None:
    repo(writer)
    stored(writer, 1, payload(number=10), NOW - page_link.SWEEP_WINDOW - timedelta(minutes=1))  # before the window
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
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\nEN:\nNewer.")]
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


def scans(writer: Connection, sql: str, params: Any) -> list[tuple[str, int]]:
    """The scans of `hub.github_delivery_raw` in the executed plan of `sql` (`EXPLAIN ANALYZE`): the index each reads
    and the rows it read - the rows it returned and the rows a filter removed, times its loops."""
    writer.execute("SET enable_seqscan = off")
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
    """Finding 1 of Review 1 of #2319: the page bounds the rows scanned, not only the rows noted - 200 stored rows
    the job never notes, a page of 20 reads 20 rows of the primary key and no more."""
    many(writer, 200, 200)
    params = {"after": 200, "until": 400, "kinds": ["owner"], "limit": 20}
    assert [(index, read <= 20) for index, read in scans(writer, page_link.SWEEP, params)] == [
        ("github_delivery_raw_pkey", True)
    ]
    rows = writer.execute(page_link.SWEEP, params).fetchall()
    assert [seq for seq, _ in rows] == list(range(201, 221))
    assert all(body is None for _, body in rows)  # none the job notes: no body is fetched


def test_the_window_statement_reads_one_row_of_each_index(writer: Connection) -> None:
    many(writer, 0, 100)
    found = scans(writer, page_link.WINDOW, {"start": NOW - page_link.SWEEP_WINDOW})
    assert sorted(found) == [("github_delivery_raw_pkey", 1), ("github_delivery_raw_received", 1)]
    row = writer.execute(page_link.WINDOW, {"start": NOW - page_link.SWEEP_WINDOW}).fetchone()
    assert row is not None
    assert row[1] == 100
    assert 1 <= row[0] <= 100  # a delivery of the window (they arrived at the same moment here)


def test_the_coordinated_statement_reads_by_the_listed_name(writer: Connection) -> None:
    writer.execute("SET enable_seqscan = off")
    plan = json.dumps(writer.execute("EXPLAIN (FORMAT JSON) " + page_link.COORDINATED, ([ORG], TYPED)).fetchone())
    assert "core_repo_listed_name" in plan


# ------------------------------------------------------------------------------------------------- the switch


def test_off_nothing_is_noted_and_the_pass_drops_what_was_noted(pool: Pool) -> None:
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 5, NOW)
    assert page_link.run_pass(pool, LATER, double, on=False, origin=ORIGIN, pending=pending) == {}
    assert len(pending) == 0
    assert double.texts == []
    assert not pending.note("pull_request", payload(), 6, NOW)  # switched off: nothing is noted


def test_only_opened_and_edited_deliveries_of_a_pull_request_are_noted() -> None:
    found = page_link.noted_of("pull_request", payload(), 1, NOW)
    assert found == page_link.Noted(TYPED, 12, "EN:\nOne.", 1, NOW, "a-person", "opened")
    assert page_link.noted_of("pull_request", payload(body=None), 1, NOW) == page_link.Noted(
        TYPED, 12, "", 1, NOW, "a-person", "opened"
    )
    spoiled: list[tuple[str, dict[str, Any]]] = [
        ("pull_request", payload("synchronize")),
        ("issues", payload()),
        ("pull_request", payload(number=0)),
        (
            "pull_request",
            {"action": "opened", "pull_request": {"number": 1, "body": 5}, "repository": {"full_name": REPO}},
        ),
        ("pull_request", {"action": "opened", "pull_request": {"number": 1}, "repository": {}}),
    ]
    for event, delivery in spoiled:
        assert page_link.noted_of(event, delivery, 1, NOW) is None


def test_a_failure_of_one_pull_request_is_counted_and_the_pass_goes_on(writer: Connection, pool: Pool) -> None:
    class Broken(Writer):
        def text(self, target: Target, body: str) -> str:
            raise RuntimeError("x")

    repo(writer)
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    pending.note("pull_request", payload(number=13), 6, NOW)
    assert run(pool, pending, Broken()) == {page_link.FAILED: 2}
    assert len(pending) == 2  # a failure decides nothing: both are judged again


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
    assert page_link.run_job(context) == {}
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


# ------------------------------------------------------------------------------------------------- the writer


class Source:
    """A provider double of `TextWriter`: its scoped client answers `status`, or the provider refuses with `error`."""

    def __init__(self, status: int = 200, error: DfxAppError | None = None, at: str = "request") -> None:
        self.status, self.error, self.at = status, error, at
        self.sent: list[tuple[str, str, Any]] = []

    def role(self, name: str) -> Any:
        assert name == "coordinator"
        return self

    def client(self, operation: str, name: str, *, tenant: str) -> Any:
        assert operation == page_link.OPERATION
        if self.error is not None and self.at == "client":
            raise self.error
        return self

    def request(self, method: str, path: str, *, json: Any) -> Any:
        if self.error is not None and self.at == "request":
            raise self.error
        self.sent.append((method, path, json))
        return SimpleNamespace(status=self.status, data={"number": 12, "updated_at": "2026-11-21T12:00:01Z"})


@pytest.mark.parametrize(
    ("source", "outcome"),
    [
        (Source(), machine.DONE_WRITE),
        (Source(422), "refused:http_422"),
        (Source(502), "unclear:http_502"),
        (Source(error=DfxAppError("timeout")), "unclear:timeout"),
        (Source(error=DfxAppError("rate_limited", 429)), "held:http_429"),
        (Source(error=DfxAppError("rate_limited", 403)), "held:http_403"),
        (Source(error=DfxAppError("throttled")), "held:throttled"),
        (Source(error=DfxAppError("unauthorized", 401)), "held:unauthorized"),
        (Source(error=DfxAppError("not_granted", 422), at="client"), "held:not_granted"),
        (None, "held:no_provider"),
    ],
)
def test_the_text_writer_sends_one_patch_of_the_body(source: Source | None, outcome: str) -> None:
    text_writer = page_link.TextWriter(source=lambda: source)  # type: ignore[arg-type,return-value]
    answer, updated = text_writer.text(Target(repo=REPO, number=12, org=ORG), "x")
    assert answer == outcome
    # GitHub's `updated_at` of the write, as its answer names it: the start of the window of a crossing update
    assert updated == (datetime(2026, 11, 21, 12, 0, 1, tzinfo=UTC) if outcome == machine.DONE_WRITE else None)
    if outcome == machine.DONE_WRITE and source is not None:
        assert source.sent == [("PATCH", f"/repos/{REPO}/pulls/12", {"body": "x"})]


def test_the_operation_pull_text_sends_only_the_body_of_one_pull_request() -> None:
    operation = identity.load().operations["pull.text"]
    assert (operation.role, dict(operation.permissions)) == (
        "coordinator",
        {"metadata": "read", "pull_requests": "write"},
    )
    client = ScopedClient(SimpleNamespace(approval_names=frozenset()), operation, REPO, None, None)  # type: ignore[arg-type]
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


# ------------------------------------------------------------------------------------------------- Review 1 of a0dec5f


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
    assert page_link.run_job(context) == {"swept": 1}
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
    assert (pending.sweep_from, pending.sweep_until) == (41, 41)  # the window: the newest stored delivery then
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


# ------------------------------------------------------------------------------------------------- Review 1 of a5b403e


def test_a_swept_older_delivery_is_never_written_over_a_newer_stored_one(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The invariant: the job never writes a text older than a delivery the hub already stored for that pull request.
    One row a pass: the opened delivery of pull request 70 is noted and settles while its newer edit lies several
    settle intervals of pages further on; it is judged `superseded` and nothing is written for it, and only the newest
    text gets the line."""
    monkeypatch.setattr(page_link, "SWEEP_PAGE", 1)
    monkeypatch.setattr(page_link, "SWEEP_PAGES", 1)
    repo(writer)
    stored(writer, 1, payload(number=70, body="EN:\nOld."), NOW - timedelta(minutes=30))
    for seq, number in ((2, 71), (3, 72), (4, 73)):
        line = f"{ORIGIN}/github/{REPO}/pull/{number}"
        stored(writer, seq, payload(number=number, body=f"{line}\n\nx"), NOW - timedelta(minutes=30 - seq))
    stored(writer, 5, payload("edited", "EN:\nNew.", number=70), NOW - timedelta(minutes=10))
    pending, double = page_link.Pending(), Writer()
    outcomes: dict[str, int] = {}
    for step in range(8):
        found = run(pool, pending, double, NOW + timedelta(seconds=step * (page_link.SETTLE_SECONDS + 1)))
        for name, count in found.items():
            outcomes[name] = outcomes.get(name, 0) + count
    newest = f"{ORIGIN}/github/{REPO}/pull/70\n\nEN:\nNew."
    assert double.texts == [(Target(repo=REPO, number=70, org=ORG), newest)]
    assert outcomes[page_link.SUPERSEDED] == 1
    assert outcomes[page_link.PRESENT] == 3
    assert outcomes[page_link.WRITTEN] == 1


def test_a_live_note_older_than_a_stored_delivery_the_relay_has_not_handed_on_yet_writes_nothing(
    writer: Connection, pool: Pool
) -> None:
    repo(writer)
    stored(writer, 80, payload(number=12, body="EN:\nOld."), NOW - timedelta(seconds=30))
    stored(writer, 81, payload("edited", "EN:\nNew.", number=12), NOW - timedelta(seconds=20))
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(number=12, body="EN:\nOld."), 80, NOW)
    assert run(pool, pending, double) == {page_link.SUPERSEDED: 1}
    assert double.texts == []
    # the newer one, once noted, is written
    pending.note("pull_request", payload("edited", "EN:\nNew.", number=12), 81, LATER)
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.WRITTEN: 1}
    assert double.texts[0][1] == f"{LINE}\n\nEN:\nNew."


def test_the_newer_statement_scans_at_most_its_limit_whatever_the_table_holds(writer: Connection) -> None:
    """Finding 1 of Review 1 of #2319: the limit bounds the rows scanned, not only the rows that match - 200 stored
    rows newer than the note that the job never notes, a check of 20 reads 20 rows of the primary key and no more."""
    many(writer, 1, 200)
    params = {"seq": 1, "repo": REPO, "number": "12", "kinds": page_link.noted_kinds(), "limit": 20}
    assert [(index, read <= 20) for index, read in scans(writer, page_link.NEWER, params)] == [
        ("github_delivery_raw_pkey", True)
    ]
    rows = writer.execute(page_link.NEWER, params).fetchall()
    assert [seq for seq, _ in rows] == list(range(2, 22))
    assert all(body is None for _, body in rows)


def test_the_newer_statement_returns_a_text_only_for_the_same_pull_request(writer: Connection) -> None:
    """Review 1 of #2319 at d9cd89e1: `NEWER` returns the body only of a row of the same pull request number, never of
    another pull request of the repository - also not of one whose number starts with the same digits."""
    stored(writer, 1, payload(), NOW)
    stored(writer, 2, payload("edited", number=13), NOW)
    stored(writer, 3, payload("edited", number=120), NOW)
    stored(writer, 4, payload("edited", number=12), NOW)
    params = {"seq": 1, "repo": REPO, "number": "12", "kinds": page_link.noted_kinds(), "limit": 20}
    rows = writer.execute(page_link.NEWER, params).fetchall()
    assert [(seq, body is not None) for seq, body in rows] == [(2, False), (3, False), (4, True)]


def test_an_unchecked_note_over_rows_of_other_repositories_goes_on_from_the_last_row_read(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows the job never notes count for the limit of the check: past it the note stays `unchecked` with the last row
    read, and the next check goes on from there until it reaches the end."""
    monkeypatch.setattr(page_link, "NEWER_LIMIT", 3)
    repo(writer)
    stored(writer, 300, payload(), NOW)
    many(writer, 300, 4)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 300, NOW)
    assert run(pool, pending, double) == {page_link.UNCHECKED: 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=1)) == {page_link.WRITTEN: 1}
    assert len(double.texts) == 1


# ------------------------------------------------------------------------------------------------- Review 1 of fc5147b


def test_a_newer_copy_of_an_app_hook_is_no_newer_delivery_and_the_noted_one_is_written(
    writer: Connection, owner: Connection, pool: Pool
) -> None:
    """The one definition: an `app` hook's copy of a delivery is stored but never noted (the relay hands it to no
    reader), so the check before the write does not count it either - the noted owner copy is written."""
    repo(writer)
    stored(writer, 100, payload(), NOW)
    stored(writer, 101, payload(), NOW, hook=app_hook(owner))  # the App's own copy, stored after the owner's
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 100, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}
    assert double.texts[0][1] == f"{LINE}\n\nEN:\nOne."


def test_rows_the_job_never_notes_are_no_newer_delivery(writer: Connection, pool: Pool) -> None:
    """Out of form, another action, another event, another pull request: no row of these is noted, and none counts as
    newer."""
    repo(writer)
    stored(writer, 110, payload(), NOW)
    stored(writer, 111, payload("synchronize"), NOW)
    stored(writer, 112, payload(), NOW, event="issues")
    stored(writer, 113, payload(number=99), NOW)
    stored(writer, 114, {"action": "edited", "pull_request": {"number": 12, "body": 5}, "repository": {}}, NOW)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 110, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}


def test_an_unchecked_note_is_checked_on_from_where_it_stopped_until_it_is_settled(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page_link, "NEWER_LIMIT", 2)
    repo(writer)
    stored(writer, 120, payload(), NOW)
    for seq, number in ((121, 21), (122, 22), (123, 23)):
        stored(writer, seq, payload(number=number), NOW)
    pending, double = fresh(), Writer()
    pending.note("pull_request", payload(), 120, NOW)
    assert run(pool, pending, double) == {page_link.UNCHECKED: 1}
    assert len(pending) == 1  # kept, checked up to the last row read
    assert run(pool, pending, double, LATER + timedelta(seconds=1)) == {page_link.WRITTEN: 1}
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\nEN:\nOne.")]
    # and a newer delivery beyond the first rows still supersedes it
    stored(writer, 130, payload(number=13), NOW)
    for seq, number in ((131, 31), (132, 32)):
        stored(writer, seq, payload(number=number), NOW)
    stored(writer, 133, payload("edited", "EN:\nNewer.", number=13), NOW)
    pending.note("pull_request", payload(number=13), 130, NOW)
    assert run(pool, pending, double, LATER + timedelta(seconds=2)) == {page_link.UNCHECKED: 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=3)) == {page_link.SUPERSEDED: 1}
    assert len(double.texts) == 1


# ------------------------------------------------------------------------------------------------- Review 1 of bcc56d6


@pytest.mark.parametrize("missing", ["provider", "scope"])
def test_a_note_judged_while_there_is_no_writer_stays_and_is_written_once_the_writer_is_ready(
    writer: Connection, pool: Pool, missing: str
) -> None:
    """Before `dfx_app.verify` the provider is not ready, before the merge executor's first read the scope is not
    known: a pass judges nothing, the note stays (`waiting`), and it is written once the writer is ready."""
    repo(writer)
    pending = fresh()
    pending.note("pull_request", payload(), 5, NOW)
    waiting = Writer(acting=missing != "provider", known=missing != "scope")
    assert run(pool, pending, waiting) == {page_link.WAITING: 1}
    assert run(pool, pending, waiting, LATER + timedelta(seconds=30)) == {page_link.WAITING: 1}
    assert (len(pending), waiting.texts) == (1, [])
    double = Writer()
    assert run(pool, pending, double, LATER + timedelta(seconds=31)) == {page_link.WRITTEN: 1}
    assert double.texts == [(Target(repo=REPO, number=12, org=ORG), f"{LINE}\n\nEN:\nOne.")]
    assert len(pending) == 0


def test_switched_off_a_waiting_note_is_dropped_and_nothing_is_written(pool: Pool) -> None:
    pending, waiting = fresh(), Writer(acting=False)
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, waiting) == {page_link.WAITING: 1}
    assert page_link.run_pass(pool, LATER, Writer(), on=False, origin=ORIGIN, pending=pending) == {}
    assert len(pending) == 0
    assert page_link.run_pass(pool, LATER, Writer(), on=False, origin=ORIGIN, pending=pending) == {}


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
    assert sorted(body for _, body in double.texts) == [
        f"{ORIGIN}/github/{REPO}/pull/41\n\nEN:\nOne.",
        f"{ORIGIN}/github/{REPO}/pull/42\n\nEN:\nTwo.",
    ]


@pytest.mark.parametrize("outcome", ["held:http_429", "held:throttled", "held:no_provider", "unclear:timeout"])
def test_a_write_that_reached_nothing_or_got_no_answer_keeps_the_note(
    writer: Connection, pool: Pool, outcome: str
) -> None:
    """The rate guard's refusal (nothing was sent), GitHub's rate limit (nothing written) and an answer lost on the way
    decide nothing: the note stays and is judged again after `SETTLE_SECONDS`, then after twice as long."""
    repo(writer)
    pending, double = fresh(), Writer(outcome=outcome)
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {outcome: 1}
    assert len(pending) == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS - 1)) == {}
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {outcome: 1}
    wait = 2 * page_link.SETTLE_SECONDS  # the second wait is twice the first
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS + wait - 1)) == {}
    double.outcome = machine.DONE_WRITE
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS + wait)) == {
        page_link.WRITTEN: 1
    }
    assert len(pending) == 0
    assert len(double.texts) == 3


def test_a_newer_delivery_replaces_a_kept_note(writer: Connection, pool: Pool) -> None:
    repo(writer)
    pending, double = fresh(), Writer(outcome="held:http_429")
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {"held:http_429": 1}
    assert pending.note("pull_request", payload("edited", "EN:\nNewer."), 6, LATER)
    double.outcome = machine.DONE_WRITE
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.WRITTEN: 1}
    assert double.texts[-1][1] == f"{LINE}\n\nEN:\nNewer."


def test_a_note_never_decided_is_given_up_after_its_attempts(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(page_link, "RETRY_MAX", 2)
    repo(writer)
    pending, double = fresh(), Writer(outcome="held:not_granted")
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {"held:not_granted": 1}
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.GIVEN_UP: 1}
    assert len(pending) == 0


def test_only_a_decision_drops_a_note() -> None:
    for outcome in (
        page_link.WRITTEN,
        page_link.PRESENT,
        page_link.SUPERSEDED,
        page_link.NOT_COORDINATED,
        "refused:not_found",
        "refused:http_422",
    ):
        assert not page_link.kept(outcome), outcome
    for outcome in (page_link.NO_WRITER, page_link.FAILED, "held:http_429", "held:throttled", "unclear:http_502"):
        assert page_link.kept(outcome), outcome


# ------------------------------------------------------------------------------------------------- Review 1 of 2b8e6fd


WRITE = NOW + timedelta(seconds=2)
"""GitHub's `updated_at` of the job's first write in the crossing tests, as GitHub answers the write."""


class GitHub(Writer):
    """The writer double that also keeps the text GitHub holds for pull request 12: each write replaces it, and GitHub
    answers it with `at`, its `updated_at` of the pull request."""

    def __init__(self, body: str, at: datetime = WRITE) -> None:
        super().__init__()
        self.body, self.at = body, at

    def text(self, target: Target, body: str) -> tuple[str, datetime | None]:  # type: ignore[override]
        outcome = super().text(target, body)
        if outcome != machine.DONE_WRITE:
            return outcome, None
        self.body = body
        return outcome, self.at


def crossed(
    writer: Connection, pool: Pool, update: str, order: str, noted_at: datetime = LATER
) -> tuple[page_link.Pending, GitHub, str]:
    """The job writes the line into an opened text (seq 5) while an update with the text `update` crosses its write.
    `order` names what reached GitHub first: `update` (the job's write overwrote it, GitHub holds the job's text; the
    update's `updated_at` is a second before the write's, `WRITE`) or `job` (the update came after the write, GitHub
    holds the update; a second after it). The update's delivery and the echo of the job's write (`updated_at` `WRITE`)
    are stored in the order GitHub sent them, and the update is noted at `noted_at` - however late the relay hands it
    on; the echo is not noted. Answers the pending set, the GitHub double and the job's first text."""
    repo(writer)
    pending, github = fresh(), GitHub("EN:\nOne.")
    stored(writer, 5, payload(), NOW)
    pending.note("pull_request", payload(), 5, NOW)
    if order == "update":
        github.body = update  # the update reaches GitHub first; the job's write below overwrites it
    assert run(pool, pending, github) == {page_link.WRITTEN: 1}
    first_text = github.texts[0][1]
    assert first_text == f"{LINE}\n\nEN:\nOne."
    if order == "job":
        github.body = update  # the update reaches GitHub after the job's write
    edit = payload("edited", update, updated=WRITE + timedelta(seconds=-1 if order == "update" else 1))
    echo = payload("edited", first_text, sender=page_link.own_login(), updated=WRITE)
    sent = [(7, edit), (8, echo)] if order == "update" else [(7, echo), (8, edit)]
    for seq, delivery in sent:
        stored(writer, seq, delivery, LATER)
        assert pending.note("pull_request", delivery, seq, noted_at) is (delivery is edit)
    assert pending.echoes == 1
    return pending, github, first_text


@pytest.mark.parametrize("order", ["update", "job"])
def test_crossing_text_already_carries_the_line(writer: Connection, pool: Pool, order: str) -> None:
    """Review 1 of the job: a person's edit whose text already carries the line crosses the job's write. Its note is no
    echo and carries another text than the job wrote, so the job writes that text once - with the line first it is the
    same text - and GitHub's answer is the outcome; the late echo of the first write and the echo of the second write
    are never noted, the job writes nothing more, and GitHub holds the person's text, whichever reached it first."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    pending, github, first_text = crossed(writer, pool, update, order)
    assert github.body == (first_text if order == "update" else update)  # the overwritten edit, or the edit itself
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, settled) == {page_link.WRITTEN: 1}
    assert github.texts[1] == (Target(repo=REPO, number=12, org=ORG), update)  # once, the person's text as it is
    assert github.body == update
    late_echo = payload("edited", first_text, sender=page_link.own_login())
    assert not pending.note("pull_request", late_echo, 9, settled)  # the first write's echo, after the second write
    second_echo = payload("edited", update, sender=page_link.own_login())
    assert not pending.note("pull_request", second_echo, 10, settled)
    assert run(pool, pending, github, settled + timedelta(seconds=page_link.SETTLE_SECONDS + 1)) == {}
    assert len(github.texts) == 2  # nothing more is written
    assert github.body == update  # nothing is lost


@pytest.mark.parametrize("order", ["update", "job"])
def test_a_crossing_update_without_the_line_gets_it_first_and_nothing_older_comes_back(
    writer: Connection, pool: Pool, order: str
) -> None:
    """A crossing update without the line: the job writes it once with the line first, and GitHub ends with the
    update's text with the line, never the job's older one."""
    update = "EN:\nThe person's text."
    pending, github, first_text = crossed(writer, pool, update, order)
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, settled) == {page_link.WRITTEN: 1}
    assert github.body == f"{LINE}\n\n{update}"
    assert not pending.note("pull_request", payload("edited", first_text, sender=page_link.own_login()), 9, settled)
    assert run(pool, pending, github, settled + timedelta(seconds=page_link.SETTLE_SECONDS + 1)) == {}
    assert len(github.texts) == 2
    assert github.body == f"{LINE}\n\n{update}"


def test_a_crossing_write_that_reached_nothing_is_tried_again_with_the_crossing_text(
    writer: Connection, pool: Pool
) -> None:
    """A crossing write held by the rate guard reaches nothing at GitHub: the note stays, the texts the job wrote before
    stay known, and the next attempt writes the crossing text once more; nothing falls back to `present`."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    pending, github, first_text = crossed(writer, pool, update, "update")
    github.outcome = "held:http_429"
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, settled) == {"held:http_429": 1}
    github.body = first_text  # a held write changed nothing at GitHub
    assert len(pending) == 1  # the note stays
    assert pending.crossing(noted_edit(update, 7, settled))  # the first write's text is still known, the held one not
    github.outcome = machine.DONE_WRITE
    assert run(pool, pending, github, settled + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.WRITTEN: 1}
    assert [body for _, body in github.texts] == [first_text, update, update]
    assert github.body == update


def noted_edit(body: str, seq: int, at: datetime, updated: datetime = WRITE) -> page_link.Noted:
    """The noted form of a person's `edited` delivery of pull request 12 with the text `body`, noted at `at`, with
    GitHub's `updated_at` `updated`."""
    found = page_link.noted_of("pull_request", payload("edited", body, updated=updated), seq, at)
    assert found is not None
    return found


def test_a_note_of_a_pull_request_the_job_never_wrote_is_judged_as_before(writer: Connection, pool: Pool) -> None:
    """No write of the job, no crossing: a text with the line first is `present` and nothing is written."""
    repo(writer)
    pending, double = fresh(), Writer()
    text = f"{LINE}\n\nEN:\nA person."
    pending.note("pull_request", payload("edited", text), 6, NOW)
    assert not pending.crossing(noted_edit(text, 6, NOW))
    assert run(pool, pending, double) == {page_link.PRESENT: 1}
    assert double.texts == []


def test_a_later_edit_with_the_line_first_is_no_crossing_update_and_costs_no_write(
    writer: Connection, pool: Pool
) -> None:
    """Review 1 of #2319 at d9cd89e1: the window of a crossing update (`CROSSING_MAX_SECONDS`) is measured with GitHub's
    times. A person's edit with the line first whose `updated_at` lies later than the window after GitHub's
    `updated_at` of the job's write is `present` and costs no write, also when the relay notes it at once; within the
    window, before or after the write, it would be a crossing update."""
    repo(writer)
    pending, double = fresh(), GitHub("EN:\nOne.")
    pending.note("pull_request", payload(), 5, NOW)
    assert run(pool, pending, double) == {page_link.WRITTEN: 1}  # GitHub answers the write with `WRITE`
    text = f"{LINE}\n\nEN:\nEdited later."
    window = timedelta(seconds=page_link.CROSSING_MAX_SECONDS)
    outside = WRITE + window + timedelta(seconds=1)
    assert not pending.crossing(noted_edit(text, 9, LATER, outside))
    assert not pending.crossing(noted_edit(text, 9, LATER, WRITE - window - timedelta(seconds=1)))
    assert pending.crossing(noted_edit(text, 9, LATER, WRITE + window))
    assert pending.crossing(noted_edit(text, 9, LATER, WRITE - window))
    assert pending.note("pull_request", payload("edited", text, updated=outside), 9, LATER)  # the relay is prompt
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.PRESENT: 1}
    assert len(double.texts) == 1


@pytest.mark.parametrize("order", ["update", "job"])
def test_a_crossing_update_the_relay_hands_on_late_is_still_written_once(
    writer: Connection, pool: Pool, order: str
) -> None:
    """Review 1 of #2319 at d9cd89e1: the relay notes the crossing update's delivery later than `CROSSING_MAX_SECONDS`
    after the job's write, but its `updated_at` lies within the window of GitHub's `updated_at` of the write: it is a
    crossing update, written once with the person's text, and nothing more is written."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    late = LATER + timedelta(seconds=page_link.CROSSING_MAX_SECONDS + 60)
    pending, github, _ = crossed(writer, pool, update, order, noted_at=late)
    settled = late + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, settled) == {page_link.WRITTEN: 1}
    assert [body for _, body in github.texts][1:] == [update]
    assert github.body == update
    assert run(pool, pending, github, settled + timedelta(seconds=page_link.SETTLE_SECONDS + 1)) == {}
    assert len(github.texts) == 2


@pytest.mark.parametrize("via", ["sweep", "relay"])
@pytest.mark.parametrize("order", ["update", "job"])
def test_a_restart_between_the_write_and_the_crossing_update_still_writes_it_once(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch, order: str, via: str
) -> None:
    """Review 1 of #2319 at d9cd89e1: the hub process starts again between the job's write and the judgement of the
    update that crossed it, whose text carries the line. The new process knows no written text; the App's stored
    `edited` delivery of the pull request stands for the job's write, with its text and its `updated_at`
    (`Pending.noting`, `adopted`), so the crossing update is written once - an App delivery stored before the start
    (Review 1 at df353618). `via`: the start sweep notes the update, or the relay notes it before the sweep - one row a
    pass - has read the App's delivery; the note then waits as a kept note (`held:sweep`) until the sweep read the
    rows stored before it, or the check of a newer delivery reads it."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    crossed(writer, pool, update, order)  # the first process: written, the update stored and noted, then it stops
    github = GitHub(f"{LINE}\n\nEN:\nOne." if order == "update" else update)
    restarted = page_link.Pending()  # a new process: nothing noted, nothing written known
    restarted.switch(True)
    start = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    outcomes: dict[str, int] = {}
    if via == "relay":
        monkeypatch.setattr(page_link, "SWEEP_PAGE", 1)
        monkeypatch.setattr(page_link, "SWEEP_PAGES", 1)
        edit_seq = 7 if order == "update" else 8
        edit = payload("edited", update, updated=WRITE + timedelta(seconds=-1 if order == "update" else 1))
        assert restarted.note("pull_request", edit, edit_seq, start - timedelta(seconds=page_link.SETTLE_SECONDS))
    for step in range(6):
        found = run(pool, restarted, github, start + timedelta(seconds=step * (page_link.SETTLE_SECONDS + 1)))
        for name, count in found.items():
            outcomes[name] = outcomes.get(name, 0) + count
    assert [body for _, body in github.texts] == [update]  # once, the person's text as it is
    assert github.body == update
    assert outcomes[page_link.WRITTEN] == 1
    assert page_link.PRESENT not in outcomes
    assert restarted.adopted == 1
    assert restarted.adopt_until == 8  # the newest delivery stored before the start: the App's echo is at most it
    assert (page_link.HELD_SWEEP in outcomes) is (via == "relay")


def started(pool: Pool) -> page_link.Pending:
    """A process after its start: its first pass read the start's `WINDOW` over an empty table, so every delivery
    stored from now on is stored after the start (`Pending.adopt_until`)."""
    pending = page_link.Pending()
    pending.switch(True)
    assert run(pool, pending, Writer(), NOW - timedelta(minutes=1)) == {}
    assert pending.adopt_until == 0
    return pending


def test_a_session_creation_through_the_app_costs_no_write_of_the_job(writer: Connection, pool: Pool) -> None:
    """Review 1 of #2319 at df353618 (a): a session creates a pull request through the App - its `opened` delivery
    without the line, then the runner's second write, an `edited` delivery of the App with the line. Stored after the
    start, the App's write is no write of the job: it replaces the older note, its line is first, nothing is written."""
    repo(writer)
    pending, double = started(pool), Writer()
    opened = payload("opened", "EN:\nOne.", sender=page_link.own_login())
    second = payload("edited", f"{LINE}\n\nEN:\nOne.", sender=page_link.own_login(), updated=NOW + timedelta(seconds=1))
    for seq, delivery in ((1, opened), (2, second)):
        stored(writer, seq, delivery, NOW)
        assert pending.note("pull_request", delivery, seq, NOW)
    assert run(pool, pending, double) == {page_link.PRESENT: 1}
    assert double.texts == []
    assert pending.adopted == 0


def test_a_persons_note_followed_by_a_session_write_through_the_app_is_superseded(
    writer: Connection, pool: Pool
) -> None:
    """Review 1 of #2319 at df353618 (b): a person's note without the line, then a newer write of a session through
    the App, stored after the start: the App's delivery is a newer delivery, never the job's write - the person's note
    is `superseded`, nothing is written, and the session's text, with the line first, costs no write either."""
    repo(writer)
    pending, double = started(pool), Writer()
    stored(writer, 1, payload("edited", "EN:\nThe person's text."), NOW)
    assert pending.note("pull_request", payload("edited", "EN:\nThe person's text."), 1, NOW)
    session = payload("edited", f"{LINE}\n\nEN:\nA session.", sender=page_link.own_login())
    stored(writer, 2, session, NOW)  # stored, not relayed yet
    assert run(pool, pending, double) == {page_link.SUPERSEDED: 1}
    assert pending.note("pull_request", session, 2, LATER)
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.PRESENT: 1}
    assert double.texts == []
    assert pending.adopted == 0


def test_a_crossing_write_without_an_answer_is_sent_again_and_its_echo_costs_no_further_write(
    writer: Connection, pool: Pool
) -> None:
    """Review 1 of #2319 at 7cbdb62a (1): a crossing text that carries the line, whose write got no usable answer
    (`unclear:timeout`, it did not land), is no text GitHub confirmed: the retry still judges it a crossing update and
    sends it again; once that write landed, its echo is left out and nothing more is written."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    pending, github, first_text = crossed(writer, pool, update, "update")
    github.outcome = "unclear:timeout"
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, settled) == {"unclear:timeout": 1}
    assert github.body == first_text  # the write did not land
    github.outcome = machine.DONE_WRITE
    retried = settled + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert run(pool, pending, github, retried) == {page_link.WRITTEN: 1}
    assert [body for _, body in github.texts] == [first_text, update, update]
    assert github.body == update
    echo = payload("edited", update, sender=page_link.own_login(), updated=WRITE)
    assert not pending.note("pull_request", echo, 9, retried)  # the landed retry's echo
    assert run(pool, pending, github, retried + timedelta(seconds=page_link.SETTLE_SECONDS + 1)) == {}
    assert len(github.texts) == 3


def test_a_note_waiting_for_a_sweep_that_moves_on_spends_no_try_and_is_written_once(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2319 at 7cbdb62a (2): after a start the relay notes a crossing edit with the line before the start
    sweep - one row a pass - has read the job's write stored before the start. Each pass the sweep moves on, so the
    waiting note (`held:sweep`) spends no try and is never given up, also past `RETRY_MAX` passes; once the sweep reads
    the job's write, the crossing edit is written once."""
    monkeypatch.setattr(page_link, "SWEEP_PAGE", 1)
    monkeypatch.setattr(page_link, "SWEEP_PAGES", 1)
    monkeypatch.setattr(page_link, "RETRY_MAX", 2)
    repo(writer)
    many(writer, 0, 5)  # five stored deliveries the job never notes, read one a pass
    written = f"{LINE}\n\nEN:\nOne."
    stored(writer, 6, payload("edited", written, sender=page_link.own_login(), updated=WRITE), NOW)  # the job's write
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    edit = payload("edited", update, updated=WRITE + timedelta(seconds=1))
    stored(writer, 7, edit, NOW)
    pending, github = page_link.Pending(), GitHub(update)
    pending.switch(True)
    assert pending.note("pull_request", edit, 7, NOW)  # the relay, before the job's first pass
    outcomes: dict[str, int] = {}
    for step in range(8):
        found = run(pool, pending, github, LATER + timedelta(seconds=step * (page_link.SETTLE_SECONDS + 1)))
        for name, count in found.items():
            outcomes[name] = outcomes.get(name, 0) + count
    assert outcomes[page_link.HELD_SWEEP] > page_link.RETRY_MAX  # waited longer than the tries a stall may spend
    assert page_link.GIVEN_UP not in outcomes
    assert outcomes[page_link.WRITTEN] == 1
    assert [body for _, body in github.texts] == [update]
    assert pending.adopted == 1


def test_a_note_waiting_for_a_stalled_sweep_is_given_up_after_its_attempts(
    writer: Connection, pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hint of Review 1 at df353618 and Review 1 at 7cbdb62a (2): a text with the line first that waits for the
    sweep after a start (`Pending.swept_to`) is a kept note (`held:sweep`); in a pass in which the sweep does not move
    on - here it has no room - it spends a try, so it is given up after `RETRY_MAX` tries instead of waiting forever;
    nothing is written."""
    monkeypatch.setattr(page_link, "RETRY_MAX", 2)
    repo(writer)
    pending, double = page_link.Pending(limit=1), Writer()
    pending.switch(True)
    pending.started, pending.adopt_until = True, 100
    pending.sweep_from, pending.sweep_until = 1, 100  # a start sweep under way that has read nothing yet
    assert pending.note("pull_request", payload("edited", f"{LINE}\n\nEN:\nA person."), 50, NOW)
    assert pending.room() == 0  # the sweep waits for room
    assert run(pool, pending, double) == {page_link.HELD_SWEEP: 1}
    assert len(pending) == 1
    assert run(pool, pending, double, LATER + timedelta(seconds=page_link.SETTLE_SECONDS)) == {page_link.GIVEN_UP: 1}
    assert len(pending) == 0
    assert double.texts == []


def test_switched_off_everything_is_as_before(writer: Connection, pool: Pool) -> None:
    """The switch `pull_page_link` off: the relay notes nothing, a pass reads and writes nothing, and the texts the job
    wrote are given up, so nothing of the job acts on a pull request."""
    update = f"{LINE}\n\nEN:\nThe person's text, with the line."
    pending, github, _ = crossed(writer, pool, update, "update")
    settled = LATER + timedelta(seconds=page_link.SETTLE_SECONDS)
    assert page_link.run_pass(pool, settled, github, on=False, origin=ORIGIN, pending=pending) == {}
    assert len(pending) == 0
    assert len(github.texts) == 1  # the crossing write is not made: the job does nothing while off
    assert not pending.note("pull_request", payload("edited", update), 12, settled)
    relay._page_switch(SimpleNamespace(config=SimpleNamespace(features=Switches("local"))))
    delivery = SimpleNamespace(event="pull_request", seq=13, received_at=settled, kind="owner")
    relay._note(delivery, payload("edited", update), settled)  # type: ignore[arg-type]
    assert len(page_link.PENDING) == 0
    pending.switch(True)  # on again: the texts written before the switch went off are not known any more
    assert not pending.crossing(noted_edit(update, 14, settled))
