"""U-HUB-pull-overview-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87, V51): a save of the open pull request
overview of the core organization - the list changing from 8 to 9 entries and back, and an unchanged list - answers
within 100 ms, each single request and each single statement measured at the hub (`agent_hub.http.timing`), while
another transaction holds either lock the save took before: the global audit lock (`AUDIT_LOCK`) or the lock of the
reader's list (`agent_hub.pulls.sync.LOCK_KEY`). Both locks are taken with the same statement shape
(`SELECT pg_advisory_xact_lock(%s)`), so a figure of production alone does not tell which one a save waited for; the
test holds each in turn.

Phases, each measured with its own figures:

1. The audit lock held `HOLD_SECONDS` at a time by another transaction, again and again: `CALLS` changing saves and
   `CALLS` unchanged saves, each unchanged one the first of its write-log key (the windows are ended before it), so its
   generic row `request.write` is written and not only counted.
2. The lock of the list held the same way (a pass of the list that takes long): `CALLS` changing saves.
3. No holder, the background work beside the saves: the job `pulls.sync_overview` and the read log's passes over the
   waiting rows (`readwait.chain_all`) run again and again in a thread while `CALLS` changing saves run.

Afterwards the background work runs once more without a holder: every audit row of a save is in the chain in the
order of the saves, the chain verifies, no row waits any more, and the reader's list holds the setting's repositories.

Every figure is printed before it is checked, so a run of the code before the fix shows its figures too."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.http import limits, timing
from agent_hub.pulls import sync
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import job_summary

BOUND = 0.100
"""ADR-1191 section 1: every call and every statement within 100 ms, each single one."""
HOLD_SECONDS = 0.500
"""How long another transaction holds a lock at a time: five times the bound, so a save that waits for it is seen."""
GAP_SECONDS = 0.020
"""How long the holder lets go between two holds."""
CALLS = 20
"""Saves per kind and phase."""
ROUTE = "/v1/orgs/{org}/pull-overview"
OWNER = f"PUT {ROUTE}"
EIGHT = [f"example-org/repo-{index}" for index in range(1, 9)]
NINE = [*EIGHT, "example-org/repo-9"]


class Holder:
    """A transaction outside the hub's pool that holds the advisory lock `key` `HOLD_SECONDS`, lets go `GAP_SECONDS`,
    again and again until the block ends; the holds it got."""

    def __init__(self, database: HubDatabase, key: int) -> None:
        self.database = database
        self.key = key
        self.running = threading.Event()
        self.holding = threading.Event()
        self.holds = 0
        self.thread = threading.Thread(target=self._run, name=f"lock-holder-{key}")

    def _run(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            while self.running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (self.key,))
                    self.holds += 1
                    self.holding.set()
                    time.sleep(HOLD_SECONDS)
                time.sleep(GAP_SECONDS)

    @contextmanager
    def holds_running(self) -> Iterator[None]:
        self.running.set()
        self.thread.start()
        assert self.holding.wait(10), "the holder never took the lock"
        try:
            yield
        finally:
            self.running.clear()
            self.thread.join(30)


def _figures(found: timing.Timings, title: str, saves: int) -> tuple[list[str], int, float]:
    """The lines of the route's figures and of each statement shape of its requests, the number over the bound and the
    slowest request or statement in ms."""
    snapshot = found.snapshot()
    routes = [item for item in snapshot.routes if item.method == "PUT" and item.route == ROUTE]
    assert len(routes) == 1, routes
    route = routes[0]
    assert route.count == saves, (route.count, saves)
    lines = [f"{title}: {route.count} saves, slowest {route.largest * 1000:.1f} ms, {route.over} over 100 ms"]
    over, slowest = route.over, route.largest
    for item in sorted(snapshot.statements, key=lambda statement: -statement.largest):
        if item.owner == OWNER:
            lines.append(
                f"{title}: statement {item.shape.text[:70]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms,"
                f" {item.over} over"
            )
            over += item.over
            slowest = max(slowest, item.largest)
    print("\n".join(lines))
    return lines, over, slowest * 1000


def _measured(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


def _saves(desk: Desk, lists: Callable[[int], list[str]], *, before: Callable[[], None] | None = None) -> None:
    admin, org = desk.scene.admin.browser, desk.scene.org
    for index in range(CALLS):
        if before is not None:
            before()
        response = admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": lists(index)})
        assert response.status_code == 200, response.text


def _changing(index: int) -> list[str]:
    return NINE if index % 2 == 0 else EIGHT


@pytest.mark.timing
def test_a_save_of_the_overview_waits_for_no_lock_of_another_transaction(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 50)
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(desk.scene.org)))
    pool, org = desk.hub.pool, desk.scene.org
    admin = desk.scene.admin.browser
    try:
        assert admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": EIGHT}).status_code == 200
        with pool.connection() as connection:
            start = int(connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()[0])  # type: ignore[index]
        lines: list[str] = []
        results: list[tuple[int, float]] = []

        found = _measured(monkeypatch)
        audit = Holder(migrated_db, AUDIT_LOCK)
        with audit.holds_running():
            _saves(desk, _changing)
            changed = _figures(found, "audit lock held, changing", CALLS)
            found = _measured(monkeypatch)
            _saves(desk, lambda _index: EIGHT, before=lambda: state.hub.read_log.flush(all_windows=True))
            unchanged = _figures(found, "audit lock held, unchanged", CALLS)
        lines += [*changed[0], *unchanged[0], f"audit lock: {audit.holds} holds of {HOLD_SECONDS * 1000:.0f} ms"]
        results += [changed[1:], unchanged[1:]]

        found = _measured(monkeypatch)
        listing = Holder(migrated_db, sync.LOCK_KEY)
        with listing.holds_running():
            _saves(desk, _changing)
            held_list = _figures(found, "list lock held, changing", CALLS)
        lines += [*held_list[0], f"list lock: {listing.holds} holds of {HOLD_SECONDS * 1000:.0f} ms"]
        results.append(held_list[1:])

        found = _measured(monkeypatch)
        done = threading.Event()
        failures: list[BaseException] = []
        passes = [0]

        def background() -> None:
            while not done.is_set():
                try:
                    with timing.attributed("pulls.sync_overview", "job"):
                        sync.sync_overview(state.hub)
                    with timing.attributed("read_log", "task"):
                        readwait.chain_all(pool)
                except Exception as exc:  # reported below
                    failures.append(exc)
                    return
                passes[0] += 1

        worker = threading.Thread(target=background, name="overview-background")
        worker.start()
        try:
            _saves(desk, _changing)
        finally:
            done.set()
            worker.join(60)
        assert not failures, failures
        beside = _figures(found, "beside the background work, changing", CALLS)
        jobs = [
            item for item in found.snapshot().statements if item.owner in ("job pulls.sync_overview", "task read_log")
        ]
        job_over = sum(item.over for item in jobs)
        job_slowest = max((item.largest for item in jobs), default=0.0) * 1000
        lines += [*beside[0], f"background: {passes[0]} passes, statements slowest {job_slowest:.1f} ms, {job_over} over"]
        results.append(beside[1:])
        job_summary("`routes/test_pull_overview_lock_timing.py`: " + "; ".join(lines))

        assert all(over == 0 for over, _slowest in results), lines
        assert all(slowest <= BOUND * 1000 for _over, slowest in results), lines
        assert job_over == 0, lines
        assert passes[0] >= 1, "the background work did not run beside the saves"

        # the background work after the holders: everything waiting reaches the chain, the list follows the setting
        sync.sync_overview(state.hub)
        readwait.chain_all(pool)
        with pool.connection() as connection:
            assert readwait.status(connection)["waiting"] == 0
            assert verify_chain(connection, from_seq=start + 1).ok
            rows = connection.execute(
                "SELECT detail->>'before_count', detail->>'count' FROM hub.audit WHERE seq > %s AND action = %s"
                " ORDER BY seq",
                (start, "org.pull_overview"),
            ).fetchall()
            listed = connection.execute(
                "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND NOT coordinated",
                (org,),
            ).fetchall()
        # three phases of `CALLS` changing saves; the chain holds them in the order of the saves (8 -> 9 -> 8 ...)
        assert [(row[0], row[1]) for row in rows] == [("8", "9"), ("9", "8")] * (3 * CALLS // 2)
        assert {row[0] for row in listed} >= set(EIGHT)
        assert "example-org/repo-9" not in {row[0] for row in listed}
    finally:
        state.hub = original
