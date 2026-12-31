"""The event path of a `repository` delivery of a covered repository, from end to end (ADR-4518, CONTRIBUTING.md "Hard
rule: every event reaches the user in under one second, event-based"): GitHub's signed delivery goes through
`POST /v1/github/webhooks`, the transaction that stores it announces it with its commit, the live bus of the hub hears
that and wakes the relay, the relay's pass changes the repository's state, settles the figures and sends the frame
`pulls`, and the Agent API answers the new state.

The hub of these tests runs the real job `webhooks.relay` with the real live bus and its listener. The timed pass is
off: its interval and the delay before its first pass are a day, so the only thing that begins a pass is the wake-up
of the delivery. No test calls the relay, its job, the bus or the wake-up, and no clock moves.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.config import HubConfig
from agent_hub.http import limits, timing
from agent_hub.jobs import runner
from agent_hub.pulls import frames, shown
from agent_hub.stream import publish
from agent_hub.stream.bus import DELIVERY, DELIVERY_CHANNEL, RELAY_JOB
from agent_hub.webhooks import deliveries, relay
from agent_hub.webhooks import jobs as webhook_jobs
from agent_hub.webhooks import store as webhook_store
from tests.platform.hub.conftest import FixedClock, HubDatabase, HubHarness, start_hub
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.monitoring import test_github_webhooks_kinds_timing as hook_rows
from tests.platform.hub.pulls.routes import test_covered_pulls_timing as page
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_covered_pulls import ask, github_id_of, outside_pass, repository_delivery
from tests.platform.hub.pulls.routes.test_pull_overview import count, counts_path, get
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

DAY = 86_400.0
WAIT_SECONDS = 10.0
"""The longest a test waits for the frame: a bound for a failing test only, never a time that is judged (ADR-3753)."""
SECRET = b"\x01" * 32
TOOL = "example-org/tool"


class Stamped(publish.MemoryPublisher):
    """The recorder of the live frames that also keeps when each frame `pulls` came, and lets a test wait for one."""

    def __init__(self) -> None:
        super().__init__()
        self._came = threading.Condition()
        self._at: list[float] = []

    def publish(self, item: publish.Published) -> None:
        super().publish(item)
        if item.frame == frames.FRAME:
            with self._came:
                self._at.append(time.perf_counter())
                self._came.notify_all()

    def clear(self) -> None:
        super().clear()
        with self._came:
            self._at.clear()

    def came(self, number: int, wait: float = WAIT_SECONDS) -> float:
        """When the frame `pulls` number `number` came, waited for at most `wait` seconds."""
        with self._came:
            assert self._came.wait_for(lambda: len(self._at) >= number, wait), "the frame `pulls` never came"
            return self._at[number - 1]

    def pulls(self) -> list[dict[str, Any]]:
        return [dict(item.data) for item in self.items() if item.frame == frames.FRAME]


@pytest.fixture
def hub(
    hub_config: HubConfig, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> Iterator[HubHarness]:
    """The hub with its jobs running, of which there is the one relay as the hub registers it, its timed pass off."""
    [registered] = webhook_jobs.JOBS
    assert (registered.name, registered.wakeable) == (RELAY_JOB, True)
    woken_only = dataclasses.replace(registered, interval_seconds=DAY, initial_delay_seconds=DAY)
    yield from start_hub(hub_config, hub_pool, clock, jobs=[woken_only], run_jobs=True)


@pytest.fixture
def published() -> Iterator[Stamped]:
    recorder = Stamped()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def seed(desk: Desk) -> CoveredSeed:
    return CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def delivered(desk: Desk, action: str, name: str = "tool") -> float:
    """GitHub's `repository` delivery of `action` for `TOOL` or the repository `name` of that owner, signed as GitHub
    signs it, through the hub's route; when it was sent. It carries GitHub's ID of the repository as the hub's row
    keeps it (`github_id_of`), read before the request is timed."""
    ident = github_id_of(desk, f"example-org/{name}", 7)
    repo = Repo("example-org", name, ident, 70, "Organization", False, "main", None, 0)
    payload = {"action": action, **gh.repository(repo)}
    delivery = gh.deliver("repository", payload, deliveries.pasted_key(SECRET))
    sent = time.perf_counter()
    answer = desk.hub.anon.post("/v1/github/webhooks", content=delivery.body, headers=delivery.headers)
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "stored"
    return sent


def test_the_relay_is_woken_by_the_delivery_and_its_timed_pass_is_the_safety_net() -> None:
    [job] = webhook_jobs.JOBS
    assert (job.name, job.wakeable, job.run) == (RELAY_JOB, True, relay.run_job)
    assert job.interval_seconds == job.initial_delay_seconds == relay.PASS_SECONDS  # unchanged: no shorter timer


def test_a_transaction_without_a_bus_announces_its_delivery_itself_with_its_commit(migrated_db: HubDatabase) -> None:
    """A process that runs no live bus (a script, a test): PostgreSQL delivers the announcement at the commit of the
    transaction that stored the delivery, and never for one that is rolled back."""
    with (
        psycopg.connect(migrated_db.writer_url, autocommit=True) as listener,
        psycopg.connect(migrated_db.writer_url) as writer,
    ):
        listener.execute(f"LISTEN {DELIVERY_CHANNEL}")
        webhook_store.announce(writer)
        writer.rollback()
        webhook_store.announce(writer)
        writer.commit()
        listener.execute(f"NOTIFY {DELIVERY_CHANNEL}, 'end'")
        found = [(told.channel, told.payload) for told in listener.notifies(timeout=WAIT_SECONDS, stop_after=2)]
    assert found == [(DELIVERY_CHANNEL, DELIVERY), (DELIVERY_CHANNEL, "end")]  # one, of the committed one


def test_a_repository_delivery_reaches_the_page_by_its_own_event(
    desk: Desk, seed: CoveredSeed, published: Stamped
) -> None:
    """Review 2 of #4657 (the merge blocker): the route stored the delivery and nothing woke the relay, so the archive
    state waited for the relay's timer. Red before: with the timed pass off no frame ever comes."""
    org = str(desk.scene.org)
    seed.covered_pull(seed.covered(TOOL), 1)
    seed.covered_pull(seed.covered("example-org/kept"), 1)
    hook = {"id": uuid4(), "owner": "example-org", "secret": SECRET, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**hook, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    before = get(desk, counts_path(desk), actor=desk.scene.admin)
    assert (before["total"], before["unreadable_total"], before["pending_total"]) == (2, 0, 0)
    assert RELAY_JOB in runner._LOOPS  # the relay's loop of this hub waits, for a day or for a wake-up
    published.clear()
    began = desk.hub.clock()

    sent = delivered(desk, "archived")
    archived_ms = (published.came(1) - sent) * 1000
    assert published.pulls() == [{"org_id": org}]
    counts, said = get(desk, counts_path(desk), actor=desk.scene.admin), ask(desk, "states", desk.scene.admin)
    assert (counts["total"], [one["repo"] for one in counts["repos"]]) == (1, ["example-org/kept"])
    named = [{"name": TOOL, "reason": "archived"}]
    assert (counts["unreadable_total"], counts["unreadable"], counts["pending_total"]) == (1, named, 0)
    assert {row["repo"] for row in said["pulls"]} == {"example-org/kept"}
    assert {field: said[field] for field in shown.OUTSIDE} == {field: counts[field] for field in shown.OUTSIDE}

    sent = delivered(desk, "unarchived")
    unarchived_ms = (published.came(2) - sent) * 1000
    assert published.pulls() == [{"org_id": org}] * 2
    counts, said = get(desk, counts_path(desk), actor=desk.scene.admin), ask(desk, "states", desk.scene.admin)
    # read anew at once, and counted again only with its next complete reconciliation: until then it is pending
    waiting = [{"name": TOOL, "reason": "not_read_yet"}]
    assert (counts["unreadable_total"], counts["unreadable"]) == (0, [])
    assert (counts["pending_total"], counts["pending"], counts["total"]) == (1, waiting, 1)
    assert {field: said[field] for field in shown.OUTSIDE} == {field: counts[field] for field in shown.OUTSIDE}
    row = desk.fleet.rows(
        "SELECT state, archived, due_at, reconciled_at FROM hub.covered_repo WHERE full_name = 'example-org/tool'"
    )
    assert row == [("covered", False, desk.hub.clock(), None)]  # due at once
    assert desk.hub.clock() == began  # no clock moved
    print(
        "\nfrom the delivery's request to the frame `pulls`:"
        f" archived {archived_ms:.1f} ms, unarchived {unarchived_ms:.1f} ms"
    )


def test_more_stored_deliveries_than_one_pass_relays_are_all_handed_on_after_one_wake_up(
    desk: Desk, seed: CoveredSeed, published: Stamped
) -> None:
    """Review 2 of #4657 (the merge blocker): the announcements of many deliveries are one wake-up, and a pass hands on
    at most `relay.PASS_LIMIT` deliveries, so what a full pass left behind waited for the timed pass. A full pass now
    begins the next one itself. More than `PASS_LIMIT` deliveries are stored here without an announcement, then one
    signed delivery through the route is the one wake-up; the timed pass is off and nobody calls the relay. Red before:
    the first pass ended at `PASS_LIMIT`, and the last delivery's frame never came."""
    seed.covered_pull(seed.covered(TOOL), 1)
    hook_id = uuid4()
    hook = {"id": hook_id, "owner": "example-org", "secret": SECRET, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**hook, "created_at": seed.now - timedelta(days=9)})
    count(desk)
    outside_pass(desk)
    waiting = relay.PASS_LIMIT + 60
    for seq in range(1, waiting + 1):
        repository_delivery(desk, seed, hook_id, f"example-org/other-{seq}", "edited", seq=seq)
    position = "SELECT seq FROM hub.github_delivery_relay"
    assert desk.fleet.rows(position) == [(0,)]  # stored, and nothing began a pass
    published.clear()

    sent = delivered(desk, "archived")  # stored last, behind more than one pass
    took_ms = (published.came(1, 120.0) - sent) * 1000
    assert published.pulls() == [{"org_id": str(desk.scene.org)}]
    assert desk.fleet.rows(position) == [(waiting + 1,)]  # every one handed on, in two passes
    assert desk.fleet.rows("SELECT count(*) FROM hub.github_delivery_raw") == [(waiting + 1,)]
    counts, said = get(desk, counts_path(desk), actor=desk.scene.admin), ask(desk, "states", desk.scene.admin)
    assert counts["unreadable"] == [{"name": TOOL, "reason": "archived"}]
    assert TOOL not in [one["repo"] for one in counts["repos"]]  # its open pull request counts no more
    assert TOOL not in [row["repo"] for row in said["pulls"]]
    assert {field: said[field] for field in shown.OUTSIDE} == {field: counts[field] for field in shown.OUTSIDE}
    print(f"\n{waiting + 1} stored deliveries, one wake-up: the last one's frame `pulls` after {took_ms:.1f} ms")


ROUNDS, WARM = 25, 3
"""How often each of the two deliveries is measured in each form of the route, and how often before that."""
ACTIONS = ("archived", "unarchived")
VOLUME = (
    "github_hook",
    "github_delivery_raw",
    "github_delivery",
    "covered_repo",
    "covered_pull",
    "core_repo",
    "core_pull",
)
MEASURED = "example-org/other-1"


def at_volume(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase) -> dict[str, int]:
    """The page at its size (150 counted repositories with 1,000 open and 30,000 ended pull requests, 1,700 more
    repositories outside the figures) and the webhook tables at theirs (396 further hooks, 16 of them active; 100,000
    stored deliveries, all handed on; 1,000,000 rows of the feed); the rows of each table of `VOLUME`."""
    page.seeded(desk, owner, database)
    values = {"org": desk.scene.org, "now": desk.hub.clock(), "admin": uuid4(), "app": 990_000}
    for statement in page.OUTSIDE.split(";"):
        owner.execute(statement, values)
    for rows in (hook_rows.HOOKS, hook_rows.STORED_ROWS, hook_rows.FEED):
        hook_rows.seed(owner, rows, values)
    quiet(database, *(f"hub.{table}" for table in VOLUME))
    while page.a_pass(desk, "next_steps"):
        pass
    outside_pass(desk)
    quiet(database, *page.STORED, "hub.covered_cursor")
    return {table: int(owner.execute(f"SELECT count(*) FROM hub.{table}").fetchall()[0][0]) for table in VOLUME}


def whole_deliveries(
    desk: Desk, published: Stamped, patch: pytest.MonkeyPatch, rounds: int, *, framed: bool
) -> dict[str, tuple[float, float, float, str]]:
    """`rounds` times each delivery of `ACTIONS` for `MEASURED` through the route. Per action the slowest single request
    as the hub measured it (`agent_hub.http.timing`, the figure of its line `hub.request`, ADR-1191), its slowest
    single statement, the longest time from a request to its frame `pulls` (0 when not `framed`: nothing hands the
    delivery on), all in ms, and the requests, the statements of each and the text of that statement."""
    figures = {action: timing.Timings() for action in ACTIONS}
    frames: dict[str, list[float]] = {action: [0.0] for action in ACTIONS}
    published.clear()
    came = 0
    for _ in range(rounds):
        for action in ACTIONS:
            patch.setattr(timing, "TIMINGS", figures[action])
            sent = delivered(desk, action, MEASURED.split("/")[1])
            if framed:  # the relay's pass of this delivery ended before the next request begins
                came += 1
                frames[action].append((published.came(came) - sent) * 1000)
    found: dict[str, tuple[float, float, float, str]] = {}
    for action in ACTIONS:
        snapshot = figures[action].snapshot()
        assert snapshot.failures == 0
        [request] = [one for one in snapshot.routes if one.route.endswith("/github/webhooks")]
        assert request.count == rounds
        statements = [one for one in snapshot.statements if "github/webhooks" in one.owner]
        slowest = max(statements, key=lambda one: one.largest)
        each = sum(one.count for one in statements) / rounds
        text = " ".join(slowest.shape.text.split())[:90]
        said = f"{request.count} requests of {each:g} statements; {text}"
        found[action] = (request.largest * 1000, slowest.largest * 1000, max(frames[action]), said)
    return found


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_webhook_route_as_whole_requests_at_volume_with_and_without_the_announcement(
    desk: Desk,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    published: Stamped,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #4657: `POST /v1/github/webhooks` now announces the delivery it stored, and its figures at the hub
    were measured on a small database only. Here GitHub's signed `repository` deliveries `archived` and `unarchived` go
    through the real route of a hub with its live bus and its relay, at the rows `at_volume` names, `ROUNDS` times
    each in two forms: as the route is, where the commit's announcement wakes the relay and each delivery's frame
    `pulls` is waited for, and as it was before, with the announcement taken out (`webhook_store.announce` does
    nothing), where nothing hands the delivery on. The signing hook is the oldest active one, so every other active
    secret is compared first. The figures are printed; the test judges no time (ADR-3753) and asserts what holds on
    every machine: every request stored its delivery, each announced one was handed on and brought its frame, and
    none of the others was."""
    for kind in limits.PER_MINUTE:  # the route is measured, not the rate limit of one source
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    rows = at_volume(desk, owner, migrated_db)
    seed = CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    hook = {"id": uuid4(), "owner": "example-org", "secret": SECRET, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**hook, "created_at": seed.now - timedelta(days=400)})
    position = "SELECT seq FROM hub.github_delivery_relay"
    [(stored,)] = desk.fleet.rows(position)
    state = f"SELECT state, archived FROM hub.covered_repo WHERE full_name = '{MEASURED}'"

    warm = whole_deliveries(desk, published, monkeypatch, WARM, framed=True)
    after = whole_deliveries(desk, published, monkeypatch, ROUNDS, framed=True)
    handed = stored + 2 * (WARM + ROUNDS)
    assert desk.fleet.rows(position) == [(handed,)]
    assert desk.fleet.rows(state) == [("covered", False)]  # the last delivery unarchived it
    with monkeypatch.context() as patch:
        patch.setattr(webhook_store, "announce", lambda connection: None)
        before = whole_deliveries(desk, published, patch, ROUNDS, framed=False)
    assert desk.fleet.rows("SELECT max(seq) FROM hub.github_delivery_raw") == [(handed + 2 * ROUNDS,)]
    assert desk.fleet.rows(position) == [(handed,)]  # stored, and without the announcement nothing began a pass
    assert published.pulls() == []

    lines = ["rows: " + ", ".join(f"{table} {n:,}" for table, n in rows.items())]
    for name, found in (("with the announcement", after), ("without it, as before", before), ("warm-up", warm)):
        for action, (request, statement, frame, said) in found.items():
            took = f"slowest request {request:.1f} ms, slowest statement {statement:.1f} ms"
            to_frame = f", slowest request to frame `pulls` {frame:.1f} ms" if frame else ""
            lines.append(f"{name}, {action}: {took}{to_frame} ({said})")
    print("\n`POST /v1/github/webhooks` as whole requests at the hub:\n" + "\n".join(lines))
    job_summary("`routes/test_covered_event.py` (the webhook route at the hub): " + "; ".join(lines))
