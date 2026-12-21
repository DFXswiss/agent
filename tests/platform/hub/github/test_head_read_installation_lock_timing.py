"""U-HUB-github-head-read-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87, ADR-1778 section 9): every single
request of `PUT /v1/github-identities/{id}/head-read-installation` and every single statement under it answers within
100 ms while another transaction holds the global audit lock (`AUDIT_LOCK`) `HOLD_SECONDS` at a time, again and again,
as the production figures of [V52] showed for the sibling route `.../installation`.

Each kind is measured with its own figures, `CALLS` requests each, at the hub (`agent_hub.http.timing`):

1. changed: the authorization alternates between two installations, so every request writes its row and its audit row;
2. same: the same authorization again (unchanged, only the write log's row);
3. rejected: the record's own installation, refused `400 request_invalid` (the write log's refused row);
4. withdrawn: the authorization alternates between one installation and none (a revocation every second request).

Beside them the background work of the head read runs again and again in a thread while the lock is held: the job's
reads of the current authorization and setting (`centralbuilds.jobs.head_allowed`) and the provider's read of the
authorization (`dfx_app.binding.head_read_bound`); none of them waits for the lock, and each statement stays within
100 ms. Afterwards, without a holder, the read log's passes (`readwait.chain_all`) append every waiting row: the audit
rows of the route reach the chain in the order of the writes with their details, the chain verifies, no row waits any
more, and the authorization is the last one written. Synthetic data only.

The hold is the one of the overview's lock test of #1889 (500 ms, 20 ms apart), so both routes are measured alike.
The route's rows take the route-specific way of `agent_hub.audit.readwait` (`ORDERED` and the write log's routes),
which #1889 brings for its own route; until this route is named there, it waits for the hold and this test fails
(the violation of `docs/platform/hub-call-inventory.md`, V58)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.centralbuilds.jobs import head_allowed
from agent_hub.dfx_app.binding import Binding, head_read_bound
from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_installation_timing import APP, _record

HOLD_SECONDS = 0.500
"""How long another transaction holds the audit lock at a time: five times the bound."""
GAP_SECONDS = 0.020
"""How long the holder lets go between two holds."""
BOUND = 0.100
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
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
    lines.append(f"{kind} ({status}): {route.count} requests, slowest {slowest:.1f} ms, {route.over} over 100 ms")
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
    studio: Studio, probe: Any, path: str, kind: tuple[str, Body, int], written: list[dict[str, Any]]
) -> None:
    """`CALLS` requests of one kind, each sent into a hold; the authorizations they wrote are added to `written`."""
    _name, body, status = kind
    previous = written[-1] if written else None
    for index in range(CALLS):
        sent = body(index)
        studio.hub.clock.advance(1)
        _while_held(probe)
        response = studio.scene.admin.browser.put(path, json=sent)
        assert response.status_code == status, response.text
        if status == 200 and sent != previous:
            written.append(sent)
            previous = sent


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
        for entry in KINDS:
            kind, _body, status = entry
            found = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", found)
            worker = threading.Thread(target=background.run, name=f"head-read-background-{kind}")
            background.done.clear()
            worker.start()
            try:
                _requests(studio, probe, path, entry, written)
            finally:
                background.done.set()
                worker.join(60)
            kind_over, kind_slowest = _figures(found, kind, status, lines)
            over, slowest = over + kind_over, max(slowest, kind_slowest)
        row = probe.execute(
            "SELECT count(*) FROM hub.audit_read_wait WHERE action = %s AND chained_seq IS NULL",
            ("github.head_read_installation",),
        ).fetchone()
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


def _caught_up(studio: Studio, start: int, written: list[dict[str, Any]]) -> None:
    """Without a holder the read log's passes append every waiting row: the route's audit rows are in the chain in
    the order of the writes with their details, the chain verifies, nothing waits, and the authorization is the last
    one written."""
    readwait.chain_all(studio.hub.pool)
    with studio.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok
        rows = connection.execute(
            "SELECT detail FROM hub.audit WHERE seq > %s AND action = %s ORDER BY seq",
            (start, "github.head_read_installation"),
        ).fetchall()
    assert [row[0] for row in rows] == [{"app_id": APP["app_id"], **body} for body in written]
    last = written[-1]
    expected = None if last["installation_id"] is None else Binding(last["installation_id"], last["account_id"])
    assert head_read_bound(studio.hub.pool)(studio.org, APP["app_id"]) == expected
