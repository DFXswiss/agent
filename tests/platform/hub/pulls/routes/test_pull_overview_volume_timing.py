"""U-HUB-pull-overview-volume (timing, ADR-1191 sections 2 and 6, V51, V47, V-PR2829): the save of the open pull request
overview and the three reads of its page at the volume of `test_pull_overview_timing.py` - 50 repositories with 1,000
pull requests each (45,000 open), 100,000 rows waiting in `hub.audit_read_wait` and 1,000 waiting overview rows of
other organizations -, every single request and every statement measured at the hub (`agent_hub.http.timing`), the
scene's organization the core organization.

The waits and statements the review to-dos of V51 named without a figure at such a volume, each a test of its own on a
database of its own:

- `test_ordinary_first_and_changed_saves_at_volume`: an organization's first save (`overview._FIRST`, `shown.FIRST`)
  and saves that change the list, both with the trigger `core_pull_overview_size`, no pass beside them.
- `test_concurrent_saves_of_one_organization_at_volume`: the wait of one save for another of the same organization
  (`overview._LOCKED`, `overview._FIRST`), forced in every run as in `test_pull_overview_lock_timing.py` (`FirstHold`).
- `test_the_first_save_beside_a_held_pass_at_volume`: the first save while a pass of `coordinator.next_steps` holds the
  organization's row of `hub.core_pull_counted` it inserted or updated (`PassHolder`): the save leaves the row out
  after `shown.FIRST_WAIT_MS`.
- `test_the_reads_of_the_page_at_volume`: `open-counts`, `open-list` and `open-all` with the stored facts and figures of
  the volume, with the organization's row of `hub.core_pull_counted` and without it, so `shown.COUNTED_OR_SET` answers
  both ways.

Every figure is printed before it is checked. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests
marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every, shown
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes import test_pull_overview_lock_timing as locks
from tests.platform.hub.pulls.routes import test_pull_overview_timing as volume
from tests.platform.hub.pulls.timing_links import job_summary

BOUND_MS = maximum.DEFAULT_MS
"""ADR-4525: every request and every statement within the default maximum, each single one; no route measured here has
a higher one."""
FIRSTS = 20
"""First saves of the organization, each after its setting and its counted row were removed."""
CHANGES = 50
"""Saves that change the list."""
HELD = 5
"""First saves beside a held pass, per kind of the pass."""
READS = 50
"""Requests per read and state of the counted row."""
SETTING_ROUTE = "/v1/orgs/{org}/pull-overview"
READ_ROUTES = ("/v1/orgs/{org}/pulls/open-counts", "/v1/orgs/{org}/pulls/open-list", "/v1/orgs/{org}/pulls/open-all")
COUNTED_OR_SET = "SELECT c.repos, c.size, c.uncounted, c.known, c.counted_at, c.uncounted_named,"
"""The start of `shown.COUNTED_OR_SET`, the one statement of the state of the setting behind the reads, as the shape of
a statement keeps it (`timing.SQL_SHOWN` characters): up to the stored column `uncounted_named` (`shown.NAMED`), since
the columns of the setting after it no longer fit."""


@dataclass
class Figures:
    """The lines of a test, the requests and statements over the bound and the slowest of them in ms."""

    lines: list[str] = field(default_factory=list)
    over: int = 0
    slowest: float = 0.0

    def add(self, found: timing.Timings, title: str, routes: dict[tuple[str, str], int]) -> None:
        """Every request of `routes` (method and route, each with the number of requests the case sent) in `found` and
        every statement whose owner is one of them. Each route must have exactly its requests measured and at least one
        statement, so a case whose requests went unmeasured fails here instead of counting as 0 ms."""
        snapshot = found.snapshot()
        owners = {f"{method} {route}" for method, route in routes}
        measured = {
            (item.method, item.route): item.count for item in snapshot.routes if (item.method, item.route) in routes
        }
        assert measured == routes, (title, measured, routes)
        sampled = dict.fromkeys(owners, 0)
        for statement in snapshot.statements:
            if statement.owner in owners:
                sampled[statement.owner] += statement.count
        assert all(sampled.values()), (title, sampled)
        for item in snapshot.routes:
            if (item.method, item.route) in routes:
                self._line(
                    f"{title}: {item.method} {item.route} {item.count} requests, slowest {item.largest * 1000:.1f} ms,"
                    f" {item.over} over the maximum",
                    item.largest,
                    item.over,
                )
        for statement in sorted(snapshot.statements, key=lambda one: -one.largest):
            if statement.owner in owners:
                self._line(
                    f"{title}: {statement.owner} {statement.shape.text[:80]!r} x{statement.count}, slowest"
                    f" {statement.largest * 1000:.1f} ms, {statement.over} over",
                    statement.largest,
                    statement.over,
                )

    def _line(self, text: str, largest: float, over: int) -> None:
        print(text)
        self.lines.append(text)
        self.over += over
        self.slowest = max(self.slowest, largest * 1000)

    def judged(self, name: str) -> None:
        job_summary(f"`routes/test_pull_overview_volume_timing.py` ({name}): " + "; ".join(self.lines))
        assert self.over == 0, self.lines
        assert self.slowest <= BOUND_MS, self.lines


def _volume(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> UUID:
    """The volume of the module docstring; the scene's organization as the core organization until the test ends."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    volume.seeded(desk, owner, database)
    state = desk.hub.app.state
    core = replace(state.hub.config, core_repos_org=str(desk.scene.org))
    monkeypatch.setattr(state, "hub", replace(state.hub, config=core))
    org = UUID(str(desk.scene.org))
    assert locks._counted(desk, org) is None
    return org


def _forget(owner: psycopg.Connection[Any], org: UUID) -> None:
    """The organization without a setting and without its row of `hub.core_pull_counted`, outside every figure: its next
    save is its first one again."""
    owner.execute("DELETE FROM hub.core_pull_overview WHERE org_id = %s", (org,))
    owner.execute("DELETE FROM hub.core_pull_counted WHERE org_id = %s", (org,))


def _save(desk: Desk, repos: list[str]) -> None:
    answer = desk.scene.admin.browser.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": repos})
    assert answer.status_code == 200, answer.text
    assert answer.json()["repos"] == repos


def _rotated(step: int) -> list[str]:
    turn = 1 + step % (volume.REPOS - 1)
    return volume.SETTING[turn:] + volume.SETTING[:turn]


@pytest.mark.timing
def test_ordinary_first_and_changed_saves_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`FIRSTS` first saves of the organization's 50 entries, no pass beside them: each inserts the setting
    (`overview._FIRST`, the trigger `core_pull_overview_size` sets its size) and the organization's row of
    `hub.core_pull_counted` (`shown.FIRST`); then `CHANGES` saves that change the order, each an update of the row with
    the trigger and the audit row. Every request and every statement of the route within `BOUND_MS` at the hub."""
    org = _volume(desk, owner, migrated_db, monkeypatch)
    figures = Figures()
    found = locks._measured(monkeypatch)
    for step in range(FIRSTS):
        _forget(owner, org)
        _save(desk, _rotated(step))
        assert locks._counted(desk, org) == _rotated(step)  # the first save stored the row itself
    figures.add(found, "first save", {("PUT", SETTING_ROUTE): FIRSTS})
    assert locks._slowest(found, "INSERT INTO hub.core_pull_overview")[0] == FIRSTS  # each one `_FIRST`
    found = locks._measured(monkeypatch)
    for step in range(CHANGES):
        _save(desk, _rotated(step + 1))
    figures.add(found, "changed save", {("PUT", SETTING_ROUTE): CHANGES})
    assert locks._slowest(found, "UPDATE hub.core_pull_overview")[0] == CHANGES  # each one an update of the row
    with desk.hub.pool.connection() as connection:
        size = connection.execute("SELECT size FROM hub.core_pull_overview WHERE org_id = %s", (org,)).fetchone()
    assert size == (volume.REPOS,)  # the trigger stored the size with the names
    figures.judged("first and changed saves")


@pytest.mark.timing
def test_concurrent_saves_of_one_organization_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait of a save for another save of the same organization (Review 2 of #1889), at the volume: `locks.WRITERS`
    concurrent writers of one admin's session save `locks.CALLS` times each, the first changing save held until another
    one is seen waiting for it (`locks.FirstHold`), so the wait happens in every run. The order of the audit rows is
    asserted by `test_pull_overview_lock_timing.py`; here the figures of the wait at the volume."""
    _volume(desk, owner, migrated_db, monkeypatch)
    hold = locks.FirstHold(migrated_db)
    monkeypatch.setattr(readwait, "record", hold)
    found = locks._measured(monkeypatch)
    writers = locks.Writers(desk, migrated_db)
    figures = Figures()
    try:
        writers.run()
    finally:
        hold.close()
    figures.add(found, f"{locks.WRITERS} concurrent saves", {("PUT", SETTING_ROUTE): locks.WRITERS * locks.CALLS})
    locked = locks._slowest(found, "FROM hub.core_pull_overview WHERE org_id = %s FOR UPDATE")
    first = locks._slowest(found, "INSERT INTO hub.core_pull_overview")
    figures.lines.append(
        f"same-organization wait: `_LOCKED` slowest {locked[1]:.1f} ms of {locked[0]}, `_FIRST` slowest"
        f" {first[1]:.1f} ms of {first[0]}; the first save held {hold.held_ms:.1f} ms until another waited"
        f" ({'seen' if hold.seen else 'not seen'}); row waits seen in {writers.waits} of {writers.samples} samples"
    )
    print(figures.lines[-1])
    assert locked[0] > 0, figures.lines  # `_LOCKED` was measured
    assert hold.seen, figures.lines  # a save waited for another
    figures.judged("concurrent saves")


@pytest.mark.timing
@pytest.mark.parametrize("kind", ["insert", "update"])
def test_the_first_save_beside_a_held_pass_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """`HELD` first saves of the organization's 50 entries, each while a pass of `coordinator.next_steps` that inserted
    (`insert`) or updated (`update`, a pass stored the row before any setting) the organization's row of
    `hub.core_pull_counted` holds it `locks.HOLD_SECONDS`, twice the default maximum: the save is answered while the
    pass holds the row, and every request and statement of the route stays within `BOUND_MS`, `shown.FIRST` with its
    figure."""
    org = _volume(desk, owner, migrated_db, monkeypatch)
    figures = Figures()
    found = locks._measured(monkeypatch)
    for step in range(HELD):
        _forget(owner, org)
        if kind == "update":
            locks._next_pass(desk, org)
            assert locks._counted(desk, org) is not None
        with locks.PassHolder(desk, org, locks.HOLD_SECONDS).holding() as held:
            _save(desk, _rotated(step))
            assert held.thread.is_alive()  # answered while the pass held the row
            assert not held.release.is_set()
    figures.add(found, f"first save beside a held pass ({kind})", {("PUT", SETTING_ROUTE): HELD})
    counted = locks._slowest(found, "INSERT INTO hub.core_pull_counted")
    figures.lines.append(f"`shown.FIRST` ({kind}) slowest {counted[1]:.1f} ms of {counted[0]}")
    print(figures.lines[-1])
    assert counted[0] == HELD, figures.lines  # every save tried `shown.FIRST` beside the held pass
    figures.judged(f"first save beside a held pass, {kind}")


@pytest.mark.timing
def test_the_reads_of_the_page_at_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`READS` requests each of `open-counts` (whole and the preview of 10), `open-list` (the first page of a
    repository) and `open-all` (a page of 50 and one of 10) as a member, with the stored facts and figures of the 45,000
    open pull requests and the organization's row of `hub.core_pull_counted`, then without that row, as after a first
    save that left it out: `shown.COUNTED_OR_SET` answers the row, then the stored setting with nothing counted."""
    assert shown.COUNTED_OR_SET.startswith(COUNTED_OR_SET)
    assert len(COUNTED_OR_SET) <= timing.SQL_SHOWN
    org = _volume(desk, owner, migrated_db, monkeypatch)
    _save(desk, volume.SETTING)
    volume.counted(owner, migrated_db, str(org), desk.hub.clock())
    reader = desk.scene.reader.browser
    base = f"/v1/orgs/{org}/pulls"
    calls: dict[str, Callable[[], httpx.Response]] = {
        "open-counts": lambda: reader.get(f"{base}/open-counts"),
        "open-counts of a preview": lambda: reader.get(f"{base}/open-counts", params={"limit": "10"}),
        "open-list": lambda: reader.get(f"{base}/open-list", params={"repo": "example-org/repo-1"}),
        "open-all": lambda: reader.get(f"{base}/open-all", params={"form": every.FORM}),
        "open-all of 10": lambda: reader.get(f"{base}/open-all", params={"form": every.FORM, "limit": "10"}),
    }
    open_counts, open_list, open_all = READ_ROUTES
    # per state: two calls of `open-counts` and of `open-all` and one of `open-list`, `READS` times each, and the one
    # `open-counts` below that checks the answer
    routes = {("GET", open_counts): 2 * READS + 1, ("GET", open_list): READS, ("GET", open_all): 2 * READS}
    figures = Figures()
    for state in ("with the counted row", "without the counted row"):
        if state == "without the counted row":
            owner.execute("DELETE FROM hub.core_pull_counted WHERE org_id = %s", (org,))
        found = locks._measured(monkeypatch)
        for name, call in calls.items():
            for _ in range(READS):
                answer = call()
                assert answer.status_code == 200, (name, answer.text)
        counts = reader.get(f"{base}/open-counts").json()
        assert [row["repo"] for row in counts["repos"]][: volume.REPOS] == volume.SETTING
        if state == "without the counted row":
            assert (counts["total"], counts["uncounted"]) == (None, volume.REPOS)
        else:
            assert counts["total"] == volume.REPOS * (volume.PULLS - volume.PULLS // 10)
        figures.add(found, state, routes)
        state_reads = [item for item in found.snapshot().statements if COUNTED_OR_SET in item.shape.text]
        read_by = {item.owner for item in state_reads}
        assert {f"GET {route}" for route in READ_ROUTES} <= read_by, (state, read_by)  # each read ran it
        figures.lines.append(
            f"{state}: `shown.COUNTED_OR_SET` x{sum(item.count for item in state_reads)}, slowest"
            f" {max((item.largest for item in state_reads), default=0.0) * 1000:.1f} ms"
        )
        print(figures.lines[-1])
        assert state_reads, "no read ran `shown.COUNTED_OR_SET`"
    figures.judged("reads")
