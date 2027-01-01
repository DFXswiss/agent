"""U-HUB-github-head-read-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87, ADR-1778 section 9): every single
request of `PUT /v1/github-identities/{id}/head-read-installation` and every single statement under it answers within
the maximum while another transaction holds the global audit lock (`AUDIT_LOCK`) `HOLD_SECONDS` at a time, again and
again, as the production figures of [V52] showed for the sibling route `.../installation`.

Each kind is measured with its own figures, `CALLS` requests each, at the hub (`agent_hub.http.timing`):

1. changed: the authorization alternates between two installations, so every request writes its row and its audit row;
2. same: the same authorization again (unchanged, only the write log's row);
3. rejected: the record's own installation, refused `400 request_invalid` (the write log's refused row);
4. withdrawn: the authorization alternates between one installation and none (a revocation every second request).

Beside them the background work of the head read runs again and again in a thread while the lock is held: the job's
reads of the current authorization and setting (`centralbuilds.jobs.head_allowed`) and the provider's read of the
authorization (`dfx_app.binding.head_read_bound`); none of them waits for the lock, and each statement stays within
the maximum. Afterwards, without a holder, the read log's passes (`readwait.chain_all`) append every waiting row: the
audit rows of the route reach the chain in the order of the writes with their details, the chain verifies, no row waits
any more, and the authorization is the last one written. Synthetic data only.

The hold is the one of the overview's lock test of #1889 (500 ms, 20 ms apart), so both routes are measured alike.
The route's rows take the route-specific way of `agent_hub.audit.readwait` (`ORDERED` and `ROUTES`, migration
`20261221113000_audit_wait_head_read`); without it the route waits for the hold and this test fails, as measured for
`docs/platform/hub-call-inventory.md` V59.

The timed test runs only in a measuring run of the response times (ADR-3753). That the route and the background reads
wait for no holder of the lock is judged in every test run by
`test_the_head_read_route_answers_while_another_transaction_holds_the_audit_lock`: another transaction holds the lock
until every answer is there, so a request that waited for it would never answer."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.centralbuilds.jobs import head_allowed
from agent_hub.dfx_app.binding import Binding, head_read_bound
from agent_hub.http import limits, maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.core.test_read_log_wait import audit_lock_held
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_installation_timing import APP, _record

HOLD_SECONDS = 2 * maximum.DEFAULT_SECONDS
"""How long another transaction holds the audit lock at a time: twice the default maximum."""
GAP_SECONDS = 0.020
"""How long the holder lets go between two holds."""
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
CALLS = 20
ROUTE = "/v1/github-identities/{id}/head-read-installation"
OWNER = f"PUT {ROUTE}"
BACKGROUND = "job centralbuilds.loop"
FIRST = {"installation_id": 7373, "account_id": 3003}
SECOND = {"installation_id": 8484, "account_id": 4004}
NONE = {"installation_id": None, "account_id": None}
OWN = {"installation_id": 4242, "account_id": 3003}
"""The record's own chosen installation (refused)."""


class Holder:
    """A transaction outside the hub's pool that holds the advisory lock `key` `HOLD_SECONDS`, lets go `GAP_SECONDS`,
    again and again while the block runs; `holds` counts the holds it got."""

    def __init__(self, database: HubDatabase, key: int) -> None:
        self.database, self.key, self.holds = database, key, 0
        self.running = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"lock-holder-{key}")

    def _run(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while self.running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (self.key,))
                    self.holds += 1
                    time.sleep(HOLD_SECONDS)
                time.sleep(GAP_SECONDS)

    def __enter__(self) -> Holder:
        self.running.set()
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.running.clear()
        self.thread.join(30)


_HELD = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1"
    " AND classid = %s::bigint::oid AND objid = %s::bigint::oid)"
)
"""Whether another transaction holds the global audit lock now (a one-key advisory lock: its high and low halves)."""


_WAITING = "SELECT count(*) FROM hub.audit_read_wait WHERE action = %s AND chained_seq IS NULL"
"""The audit rows of an action that wait for their place in the chain."""


def _while_held(connection: Any) -> None:
    """Wait (outside the measured request) until the holder holds the audit lock, so every request is sent into a
    hold."""
    key = AUDIT_LOCK & 0xFFFFFFFFFFFFFFFF
    for _ in range(1000):
        found = connection.execute(_HELD, (key >> 32, key & 0xFFFFFFFF)).fetchone()
        if found is not None and found[0]:
            return
        time.sleep(0.005)
    raise AssertionError("the holder did not take the audit lock")


def _figures(found: timing.Timings, kind: str, status: int, lines: list[str]) -> tuple[int, float]:
    """The route's figures of one kind (exactly `CALLS` requests) and every statement under it and under the
    background job; the number over the bound and the slowest, in ms."""
    snapshot = found.snapshot()
    routes = [item for item in snapshot.routes if item.method == "PUT" and item.route == ROUTE]
    assert len(routes) == 1, routes
    route = routes[0]
    assert route.count == CALLS, (route.count, CALLS)
    over, slowest = route.over, route.largest * 1000
    lines.append(f"{kind} ({status}): {route.count} requests, slowest {slowest:.1f} ms, {route.over} over the maximum")
    for item in sorted(snapshot.statements, key=lambda statement: -statement.largest):
        if item.owner in (OWNER, BACKGROUND):
            lines.append(
                f"{kind}: {item.owner} {item.shape.text[:70]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms,"
                f" {item.over} over"
            )
            over += item.over
            slowest = max(slowest, item.largest * 1000)
    return over, slowest


Body = Callable[[int], dict[str, Any]]
KINDS: tuple[tuple[str, Body, int], ...] = (
    ("changed", lambda index: FIRST if index % 2 == 0 else SECOND, 200),
    ("same", lambda _index: SECOND, 200),
    ("rejected", lambda _index: OWN, 400),
    ("withdrawn", lambda index: NONE if index % 2 == 0 else FIRST, 200),
)
"""The kinds of request (module docstring): the body of the request number `index` and the status it answers."""


@dataclass
class Background:
    """The head read's background work, again and again in a thread while a kind runs (module docstring)."""

    studio: Studio
    done: threading.Event = field(default_factory=threading.Event)
    failures: list[BaseException] = field(default_factory=list)
    passes: int = 0

    def run(self) -> None:
        bound = head_read_bound(self.studio.hub.pool)
        while not self.done.is_set():
            try:
                with timing.attributed("centralbuilds.loop", "job"):
                    with self.studio.hub.pool.connection() as connection:
                        head_allowed(connection, self.studio.org, APP["app_id"], (7373, 3003))
                    bound(self.studio.org, APP["app_id"])
            except Exception as exc:  # reported by the test
                self.failures.append(exc)
                return
            self.passes += 1


def _scene(studio: Studio) -> tuple[str, int]:
    """The record with its chosen installation and the organization's setting; the route's path and the chain's
    newest `seq` before the requests."""
    record = _record(studio)
    chosen = studio.scene.admin.browser.put(
        f"/v1/github-identities/{record}/installation", json={"installation_id": 4242, "account_id": 1001}
    )
    assert chosen.status_code == 200, chosen.text
    studio.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
        studio.org,
        ["example-org/repo-1", "recipe-org/image-recipe"],
        studio.scene.admin.id,
        studio.hub.clock(),
    )
    with studio.hub.pool.connection() as connection:
        found = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
    assert found is not None
    return f"/v1/github-identities/{record}/head-read-installation", int(found[0])


def _requests(
    studio: Studio,
    put: Callable[[dict[str, Any]], httpx.Response],
    kind: tuple[str, Body, int],
    written: list[dict[str, Any]],
    calls: int = CALLS,
) -> None:
    """`calls` requests of one kind, each sent by `put` into a hold; the authorizations they wrote are added to
    `written`."""
    _name, body, status = kind
    previous = written[-1] if written else None
    for index in range(calls):
        sent = body(index)
        studio.hub.clock.advance(1)
        response = put(sent)
        assert response.status_code == status, response.text
        if status == 200 and sent != previous:
            written.append(sent)
            previous = sent


def test_the_head_read_route_answers_while_another_transaction_holds_the_audit_lock(studio: Studio) -> None:
    """Requests of every kind, and the background reads of the authorization, answer while one other transaction holds
    the global audit lock the whole time: each change stores its audit row to wait instead of waiting itself.
    Afterwards the read log's passes append the rows in the order of the writes (`_caught_up`)."""
    path, start = _scene(studio)
    pool, browser = studio.hub.pool, studio.scene.admin.browser
    written: list[dict[str, Any]] = []

    def background() -> Binding | None:
        with pool.connection() as connection:
            head_allowed(connection, studio.org, APP["app_id"], (7373, 3003))
        return head_read_bound(pool)(studio.org, APP["app_id"])

    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(pool):

        def put(sent: dict[str, Any]) -> httpx.Response:
            return worker.submit(browser.put, path, json=sent).result(timeout=10)  # a regression waits here

        for kind in KINDS:
            _requests(studio, put, kind, written, calls=2)
            assert worker.submit(background).result(timeout=10) == _bound(written[-1])
        with pool.connection() as connection:
            waiting = connection.execute(_WAITING, ("github.head_read_installation",)).fetchone()
        assert waiting == (len(written),)  # every change's row waits for its place, none is in the chain yet
    _caught_up(studio, start, written)


@pytest.mark.timing
def test_the_head_read_route_waits_for_no_audit_lock_of_another_transaction(
    studio: Studio, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 50)
    path, start = _scene(studio)
    written: list[dict[str, Any]] = []
    lines: list[str] = []
    over, slowest = 0, 0.0
    background = Background(studio)
    holder = Holder(migrated_db, AUDIT_LOCK)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as probe, holder:

        def put(sent: dict[str, Any]) -> httpx.Response:
            _while_held(probe)
            return studio.scene.admin.browser.put(path, json=sent)

        for entry in KINDS:
            kind, _body, status = entry
            found = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", found)
            worker = threading.Thread(target=background.run, name=f"head-read-background-{kind}")
            background.done.clear()
            worker.start()
            try:
                _requests(studio, put, entry, written)
            finally:
                background.done.set()
                worker.join(60)
            kind_over, kind_slowest = _figures(found, kind, status, lines)
            over, slowest = over + kind_over, max(slowest, kind_slowest)
        row = probe.execute(_WAITING, ("github.head_read_installation",)).fetchone()
    waited = 0 if row is None else int(row[0])
    lines.append(f"rows of the route that waited for their place: {waited}")
    lines.append(f"audit lock: {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms; background: {background.passes}")
    print("\n".join(lines))
    assert not background.failures, background.failures
    assert background.passes >= len(KINDS), "the background work did not run beside the requests"
    assert over == 0, lines
    assert slowest <= BOUND * 1000, lines
    # writes were sent into holds, so audit rows waited for their place instead of the requests waiting (the read
    # log's passes of the hub may append some of them in the gaps between two holds already)
    assert waited >= 1, lines
    _caught_up(studio, start, written)


def _bound(body: dict[str, Any]) -> Binding | None:
    """The authorization a request with `body` leaves."""
    return None if body["installation_id"] is None else Binding(body["installation_id"], body["account_id"])


def _caught_up(studio: Studio, start: int, written: list[dict[str, Any]]) -> None:
    """Without a holder the read log's passes append every waiting row: the route's audit rows are in the chain in
    the order of the writes with their details, the chain verifies, nothing waits, and the authorization is the last
    one written. The passes run through the hub's own read log, which first lets a sweep that runs at this moment end:
    beside it a pass would find the lock held and leave the rows waiting."""
    studio.hub.flush_read_log()
    with studio.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok
        rows = connection.execute(
            "SELECT detail FROM hub.audit WHERE seq > %s AND action = %s ORDER BY seq",
            (start, "github.head_read_installation"),
        ).fetchall()
    assert [row[0] for row in rows] == [{"app_id": APP["app_id"], **body} for body in written]
    assert head_read_bound(studio.hub.pool)(studio.org, APP["app_id"]) == _bound(written[-1])
