"""U-HUB-delivery-ledger (ADR-2032 package S1, W3 of ADR-1937): the list of deliveries, redelivery and hook health.

The App webhook of the GitHub double (`agent_doubles.github.hookdeliveries`) posts its deliveries to the hub's real
webhook route in process and lists every attempt as GitHub does; the ledger reads that list through `DoubleSource`
(the double's own list and redelivery) and writes `hub.gh_hook_health` and `hub.gh_delivery_gap`. Each case of the
plan's section 5.2 that S1 covers is one test: a delivery that never comes, one refused for its size or its owner, the
hook that fails every delivery, a wrong secret, a delivery listed late, the hub that was down, the hub that was down
for more than three days, more than 2 000 missing in one walk. The operator's route, the textfile, the lease, a failed
list request and the switch are tested here too. Every pass is `ledger.pass_hook` as the job runs it; the hub's clock
is the test's.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger
from agent_hub.deliveryledger import jobs, ledger, listing, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER, Switches
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import NO_CONTRACT, PATH, create, repo, secret_of

APP_ID = 6080269
HOOK = f"app:{APP_ID}"
SHA = "a" * 40


@dataclass
class DoubleSource:
    """The double's App webhook as a `listing.Source` (its own list and redelivery, in process)."""

    hooks: HookLedger
    sink: Callable[[str, Mapping[str, str], bytes], int]
    now: Callable[[], int]
    pages: int = 0
    failure: str | None = None
    left: int | None = None
    """The App budget `budget` answers (None: unknown)."""
    refuse_cursor: bool = False
    """While set, GitHub refuses every cursor (`422`)."""
    on_page: Callable[[], None] | None = None
    """Called before each list answer (a slow GitHub, another process)."""
    kind: str = "app"
    hook: str = HOOK

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        if self.failure is not None:
            raise listing.Failed(self.failure)
        self.pages += 1
        if self.on_page is not None:
            self.on_page()
        if cursor is not None and self.refuse_cursor:
            return 422, b"{}", None
        items, following = self.hooks.page(APP_ID, cursor, listing.PER_PAGE, self.now())
        link = None
        if following is not None:
            link = f'<https://api.github.invalid/app/hook/deliveries?per_page=100&cursor={following}>; rel="next"'
        return 200, json.dumps(items).encode(), link

    def redeliver(self, attempt_id: int) -> int:
        return self.hooks.redeliver(APP_ID, attempt_id, sink=self.sink, now=self.now())

    def budget(self, now: float) -> int | None:
        del now
        return self.left


@dataclass
class Scene:
    """The hub, its webhook of owner `DFX-Org` and the double's App webhook posting into the route."""

    watch: Watch
    secret: bytes
    hooks: HookLedger = field(default_factory=HookLedger)
    down: bool = False
    """While set, the hub is unreachable: every post the double sends fails without an answer."""
    source: DoubleSource = field(init=False)

    def __post_init__(self) -> None:
        self.hooks.configure(APP_ID, "https://hub.invalid" + PATH, self.secret)
        self.source = DoubleSource(self.hooks, self.sink, self.now)

    def now(self) -> int:
        return int(self.watch.hub.clock().timestamp())

    def sink(self, url: str, headers: Mapping[str, str], body: bytes) -> int:
        del url
        if self.down:
            return 0
        answer = self.watch.hub.anon.post(PATH, content=body, headers=dict(headers), extensions=NO_CONTRACT)
        return int(answer.status_code)

    def push(self, *, drop: bool = False, listed: bool = True, secret: bytes | None = None, after: str = SHA) -> Any:
        payload = gh.push(repo(), "refs/heads/main", "0" * 40, after, 1000)
        return self.hooks.send(
            APP_ID, "push", payload, sink=self.sink, now=self.now(), drop=drop, listed=listed, secret=secret
        )

    def run(self) -> bool:
        context = self.watch.hub.app.state.hub
        return ledger.pass_hook(context.pool, self.source, self.watch.hub.clock)

    def later(self, seconds: float = ledger.PASS_SECONDS) -> bool:
        self.watch.hub.clock.advance(seconds)
        return self.run()

    def health(self) -> dict[str, Any]:
        rows = self.watch.desk.rows(
            "SELECT compared_through, compared_at, walk_cursor, walk_missing, accepted_at, error, import_reason,"
            " open_failed, open_signature, lease_until FROM hub.gh_hook_health WHERE hook = %s",
            HOOK,
        )
        names = (
            "compared_through",
            "compared_at",
            "walk_cursor",
            "walk_missing",
            "accepted_at",
            "error",
            "import_reason",
            "open_failed",
            "open_signature",
            "lease_until",
        )
        return dict(zip(names, rows[0], strict=True)) if rows else {}

    def gaps(self) -> list[tuple[Any, ...]]:
        """`(delivery_id, reason, http_status, asks, closed_by)` of every gap, oldest first."""
        return [
            tuple(row)
            for row in self.watch.desk.rows(
                "SELECT delivery_id, reason, http_status, asks, closed_by FROM hub.gh_delivery_gap"
                " ORDER BY delivered_at, delivery_id"
            )
        ]

    def stored(self) -> int:
        return int(self.watch.desk.rows("SELECT count(*) FROM hub.github_delivery_raw")[0][0])

    def reasons(self) -> list[str]:
        with self.watch.hub.app.state.hub.pool.connection() as connection:
            found = store.health(connection)
        return ledger.reasons_of(found[0], self.watch.hub.clock())


@pytest.fixture
def stats() -> Iterator[ledger.Stats]:
    """The process's counts, fresh for each test."""
    previous = ledger.STATS
    ledger.STATS = ledger.Stats()
    yield ledger.STATS
    ledger.STATS = previous


@pytest.fixture
def scene(watch: Watch, stats: ledger.Stats) -> Scene:
    del stats
    return Scene(watch, secret_of(create(admin(watch), "DFX-Org")))


def test_the_first_pass_compares_every_listed_delivery_and_the_hook_is_healthy(scene: Scene) -> None:
    first, second = scene.push(), scene.push(after="b" * 40)
    assert (first.status_code, second.status_code) == (200, 200)
    assert scene.run()
    health = scene.health()
    assert health["compared_at"] == scene.watch.hub.clock()
    assert health["compared_through"] is not None
    assert health["walk_cursor"] is None
    assert health["accepted_at"] is not None
    assert health["lease_until"] is None
    assert scene.gaps() == []
    assert scene.reasons() == []
    assert scene.source.pages == 1


def test_a_delivery_that_never_comes_is_redelivered_and_stored_within_90_seconds(scene: Scene) -> None:
    """Plan 5.2 "never comes": GitHub tried and failed; the list names it, the redelivery arrives, the gap closes."""
    lost = scene.push(drop=True)
    assert scene.stored() == 0
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 1, None)]
    assert scene.stored() == 1  # the redelivery the pass asked for arrived at the route
    assert scene.reasons() == ["missing"]
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 1, "stored")]
    assert scene.reasons() == []
    assert scene.health()["open_failed"] == 0
    assert ledger.STATS.redelivery_count == {HOOK: 1}
    assert ledger.STATS.redelivery_longest[HOOK] <= 90
    assert ledger.STATS.closed == {(HOOK, "stored"): 1}
    assert ledger.STATS.asked == {(HOOK, "asked"): 1}


def test_a_delivery_refused_for_its_size_or_its_owner_is_settled_and_never_asked(scene: Scene) -> None:
    """Plan 5.2 "is refused for its size", and the refusals of today that keep no hook unhealthy (S1 before S2)."""
    payload = {**gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000), "padding": "x" * (2 * 1024 * 1024)}
    large = scene.hooks.send(APP_ID, "push", payload, sink=scene.sink, now=scene.now())
    foreign = scene.hooks.send(
        APP_ID,
        "push",
        gh.push(repo("Other-Org"), "refs/heads/main", "0" * 40, SHA, 1000),
        sink=scene.sink,
        now=scene.now(),
    )
    assert large is not None
    assert foreign is not None
    assert (large.status_code, foreign.status_code) == (413, 403)
    scene.run()
    gaps = {row[0]: row for row in scene.gaps()}
    assert gaps[large.delivery.delivery_id] == (large.delivery.delivery_id, "size", 413, 0, "settled")
    assert gaps[foreign.delivery.delivery_id] == (foreign.delivery.delivery_id, "owner", 403, 0, "settled")
    assert scene.reasons() == []
    scene.later()
    assert all(row[3] == 0 for row in scene.gaps())  # never asked


def test_a_hook_that_fails_every_delivery_is_unhealthy_and_its_deliveries_are_lost_after_three_asks(
    scene: Scene,
) -> None:
    """Plan 5.2 "the hook is silent", the part the list shows: GitHub sends and fails."""
    scene.down = True
    lost = scene.push()
    assert lost.status_code == 0
    scene.run()
    assert scene.reasons() == ["missing"]
    for _ in range(3):
        scene.later(ledger.REASK_SECONDS + 1)
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 3, "expired")]
    assert scene.reasons() == []
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}


def test_a_wrong_secret_raises_the_reason_and_the_gaps_are_redelivered_once_it_works_again(scene: Scene) -> None:
    """Plan 5.2 "the hook has a wrong secret": refused `401`, unhealthy at the next pass, never asked while it fails."""
    refused = scene.push(secret=b"\x01" * 32)
    assert refused.status_code == 401
    scene.run()
    assert scene.gaps() == [(refused.delivery.delivery_id, "signature", 401, 0, None)]
    assert scene.reasons() == ["signature"]
    scene.later()
    assert scene.gaps()[0][3] == 0  # not asked: a redelivery would be refused again
    scene.watch.hub.clock.advance(1)
    accepted = scene.push()  # the secret is right again (GitHub signs every delivery with the hook's secret)
    assert accepted.status_code == 200
    scene.later()
    assert scene.gaps()[0][3] == 1
    assert scene.stored() == 2
    scene.later()
    assert scene.gaps() == [(refused.delivery.delivery_id, "signature", 401, 1, "stored")]
    assert scene.reasons() == []


def test_a_delivery_github_lists_late_is_compared_by_the_next_pass(scene: Scene) -> None:
    scene.push()
    late = scene.push(drop=True, listed=False)
    scene.run()
    assert scene.gaps() == []
    scene.hooks.publish(APP_ID)
    scene.later()
    assert [row[0] for row in scene.gaps()] == [late.delivery.delivery_id]


def _passes_with_traffic(scene: Scene, seconds: float, start: int) -> None:
    """A pass every `PASS_SECONDS` for `seconds`, each after a delivery the hub holds (the compared newest delivery
    follows the clock, as on a busy hook)."""
    for index in range(int(seconds // ledger.PASS_SECONDS)):
        scene.watch.hub.clock.advance(ledger.PASS_SECONDS)
        scene.push(after=f"{start + index:040x}")
        scene.run()


@pytest.mark.parametrize(
    ("listed_after", "compared"),
    [(570, True), (990, False)],  # inside the 600 s margin; beyond the sweep's reach of 930 s
)
def test_a_delivery_listed_late_is_compared_inside_the_margin_and_only_there(
    scene: Scene, listed_after: int, compared: bool
) -> None:
    """Finding 3 and 4 of Review 1: GitHub lists a delivery `listed_after` seconds after it sent it, while the hook
    keeps sending; a sweep compares it within `LATE_SECONDS`, and nothing compares it beyond `SWEEP_REACH_SECONDS`."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(1)
    late = scene.push(drop=True, listed=False)
    _passes_with_traffic(scene, listed_after, 1000)
    assert scene.gaps() == []
    scene.hooks.publish(APP_ID)
    _passes_with_traffic(scene, ledger.SWEEP_SECONDS + ledger.PASS_SECONDS, 2000)
    assert [row[0] for row in scene.gaps()] == ([late.delivery.delivery_id] if compared else [])
    assert ledger.SWEEP_REACH_SECONDS == ledger.LATE_SECONDS + ledger.SWEEP_SECONDS + ledger.PASS_SECONDS


def test_a_hook_s_first_walk_starts_at_the_newest_stored_delivery(scene: Scene) -> None:
    """Finding 20 of Review 1: what GitHub lists below the newest stored delivery less `LATE_SECONDS` is not compared
    by a hook's first walk; with nothing stored, the walk starts at the pass less `LATE_SECONDS`."""
    old = scene.push(drop=True)
    scene.watch.hub.clock.advance(ledger.LATE_SECONDS + 1)
    near = scene.push(drop=True)
    scene.watch.hub.clock.advance(ledger.LATE_SECONDS - 10)
    scene.push()  # stored: the newest stored delivery
    scene.run()
    assert [row[0] for row in scene.gaps()] == [near.delivery.delivery_id]
    assert old.delivery.delivery_id not in {row[0] for row in scene.gaps()}


def test_a_first_walk_without_a_stored_delivery_starts_at_the_pass(scene: Scene) -> None:
    old = scene.push(drop=True)
    scene.watch.hub.clock.advance(ledger.LATE_SECONDS + 1)
    near = scene.push(drop=True)
    scene.run()
    assert [row[0] for row in scene.gaps()] == [near.delivery.delivery_id]
    assert old.delivery.delivery_id not in {row[0] for row in scene.gaps()}


def test_a_cursor_github_refuses_starts_the_walk_again_from_the_top(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 12 of Review 1."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 1)
    scene.push()
    scene.run()
    scene.down = True
    lost = [scene.push(after=f"{index:040x}") for index in range(1, 151)]
    scene.down = False
    scene.later()
    assert scene.health()["walk_cursor"] is not None
    scene.source.refuse_cursor = True
    pages = scene.source.pages
    scene.later()
    assert scene.source.pages - pages == 2  # the refused cursor, then the top of the list
    assert scene.health()["error"] is None  # the walk from the top was answered
    assert ledger.STATS.listed[(HOOK, "cursor_refused")] == 1
    assert scene.health()["walk_cursor"] is not None  # the walk from the top keeps its own next cursor
    scene.source.refuse_cursor = False
    for _ in range(4):
        scene.later()
    assert scene.health()["walk_cursor"] is None
    assert {attempt.delivery.delivery_id for attempt in lost} <= {row[0] for row in scene.gaps()}
    scene.source.refuse_cursor = True
    monkeypatch.setattr(ledger, "WALK_PAGES", 3)
    scene.down = True
    for index in range(151, 451):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.later()  # the first page, then the cursor is refused, then refused again after the restart
    assert scene.health()["error"] == "cursor_refused"


def test_the_hub_that_was_down_walks_back_and_gets_every_delivery_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan 5.2 "the hub was down": the walk goes back to the last compared delivery over several passes; nothing is
    compared before it ends, and the rows end as without the stop."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 1)
    scene.push()
    scene.run()
    compared = scene.health()["compared_at"]
    scene.down = True
    lost = [scene.push(after=f"{index:040x}") for index in range(1, 251)]
    scene.down = False
    scene.watch.hub.clock.advance(600)
    scene.run()
    assert scene.health()["compared_at"] == compared
    assert scene.health()["walk_cursor"] is not None
    assert "not_compared" in scene.reasons()
    for _ in range(200):  # `REDELIVER_PER_PASS` a pass: 125 passes ask for the 250
        if scene.health()["open_failed"] == 0 and scene.health()["walk_cursor"] is None:
            break
        scene.later()
    assert scene.stored() == 251
    assert {row[0] for row in scene.gaps()} == {attempt.delivery.delivery_id for attempt in lost}
    assert {row[4] for row in scene.gaps()} == {"stored"}
    assert scene.health()["import_reason"] is None
    assert scene.reasons() == []


def test_the_hub_down_for_more_than_three_days_asks_for_an_import(scene: Scene) -> None:
    """Plan 5.2 "down for more than 3 days": the list no longer reaches the last compared delivery."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(4 * 86_400)
    scene.down = True
    missed = scene.push()
    scene.down = False
    scene.run()
    assert scene.health()["import_reason"] == "window"
    assert scene.gaps() == [(missed.delivery.delivery_id, "failed", 0, 0, "import")]
    assert ledger.STATS.closed == {(HOOK, "import"): 1}


def test_more_than_2000_missing_in_one_walk_asks_for_an_import_instead_of_redeliveries(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan 5.2: "with 2 001 missing, expect an import"."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(ledger.MAX_MISSING + 1):
        scene.push(drop=True, after=f"{index:040x}")
    scene.run()
    health = scene.health()
    assert health["import_reason"] == "missing"
    assert health["open_failed"] == 0
    assert {row[4] for row in scene.gaps()} == {"import"}
    assert len(scene.gaps()) == ledger.MAX_MISSING + 1
    assert ledger.STATS.asked == {}


def test_exactly_2000_missing_are_redelivered(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(ledger.MAX_MISSING):
        scene.push(drop=True, after=f"{index:040x}")
    scene.run()
    assert scene.health()["import_reason"] is None
    assert scene.health()["open_failed"] == ledger.MAX_MISSING
    assert ledger.STATS.asked == {(HOOK, "asked"): ledger.REDELIVER_PER_PASS}


def test_a_failed_list_request_keeps_the_walk_and_names_its_code(scene: Scene) -> None:
    scene.push()
    scene.run()
    scene.source.failure = "rate_limited"
    scene.later()
    assert scene.health()["error"] == "rate_limited"
    assert "list_failed" in scene.reasons()
    scene.source.failure = None
    scene.later()
    assert scene.health()["error"] is None
    assert scene.reasons() == []
    assert ledger.STATS.listed == {(HOOK, "ok"): 2, (HOOK, "rate_limited"): 1}


def _claim(scene: Scene, holder: UUID) -> store.Claimed | None:
    now = scene.watch.hub.clock()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        return store.claim(
            connection, HOOK, "app", holder=holder, until=now + timedelta(seconds=ledger.LEASE_SECONDS), now=now
        )


def test_a_hook_another_process_holds_is_skipped(scene: Scene) -> None:
    scene.push()
    assert _claim(scene, uuid4()) is not None
    assert not scene.run()
    assert scene.source.pages == 0
    scene.watch.hub.clock.advance(ledger.LEASE_SECONDS)
    assert scene.run()
    assert scene.health()["lease_until"] is None


def test_a_slow_pass_stops_at_its_deadline_and_keeps_its_walk(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 11 of Review 1: no request after `DEADLINE_SECONDS`, the walk goes on in the next pass."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 10)
    scene.push()
    scene.run()
    scene.down = True
    for index in range(1, 451):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.source.redeliver = lambda attempt_id: 202  # type: ignore[method-assign]
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(25)  # GitHub answers each page in 25 s
    pages = scene.source.pages
    scene.later()
    assert scene.source.pages - pages == 3  # sent at 0, 25 and 50 s; none at 75 s
    health = scene.health()
    assert health["walk_cursor"] is not None
    assert health["lease_until"] is None
    assert ledger.STATS.asked == {}  # the deadline passed before any ask
    scene.source.on_page = None
    for _ in range(4):
        scene.later()
    assert scene.health()["walk_cursor"] is None


def test_a_pass_past_its_deadline_before_its_first_request_sends_and_keeps_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.push(drop=True)
    monkeypatch.setattr(ledger, "DEADLINE_SECONDS", 0)
    assert scene.run()
    assert scene.source.pages == 0
    health = scene.health()
    assert (health["compared_at"], health["walk_cursor"], health["error"]) == (None, None, None)
    assert scene.gaps() == []


def test_a_pass_whose_lease_another_process_took_writes_nothing_more(scene: Scene) -> None:
    """Finding 11 of Review 1: the lease has an owner; a second process that claims the hook after the lease ran out
    keeps it, and the first pass's later writes do not land."""
    scene.push()
    scene.run()
    scene.down = True
    scene.push(after="c" * 40)
    scene.down = False
    other = uuid4()

    def stolen() -> None:
        scene.source.on_page = None
        scene.watch.hub.clock.advance(ledger.LEASE_SECONDS)
        assert _claim(scene, other) is not None

    scene.source.on_page = stolen
    assert scene.later()
    assert scene.gaps() == []  # the page's comparison did not land
    holder = scene.watch.desk.rows("SELECT lease_holder FROM hub.gh_hook_health WHERE hook = %s", HOOK)[0][0]
    assert holder == other  # the first pass did not end the other's lease
    assert ledger.STATS.opened == {}


def test_a_redelivery_github_cannot_send_any_more_closes_the_gap(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.source.redeliver = lambda attempt_id: 422  # type: ignore[method-assign]
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 0, "expired")]
    assert ledger.STATS.asked == {(HOOK, "gone"): 1}


def test_a_redelivery_that_fails_to_send_counts_no_ask_and_is_asked_again(scene: Scene) -> None:
    """Finding 5 of Review 1: only an ask GitHub answered counts; a failure ends the pass's asks."""
    scene.down = True
    lost = [scene.push(after=f"{index:040x}") for index in range(2)]
    scene.down = False
    sent: list[int] = []

    def failing(attempt_id: int) -> int:
        sent.append(attempt_id)
        raise listing.Failed("unreachable")

    scene.source.redeliver = failing  # type: ignore[method-assign]
    scene.run()
    assert {row[3] for row in scene.gaps()} == {0}
    assert len(sent) == 1  # the second gap was not asked after the failure
    assert ledger.STATS.asked == {(HOOK, "unreachable"): 1}
    scene.source.redeliver = lambda attempt_id: 500  # type: ignore[method-assign]
    scene.later()
    assert {row[3] for row in scene.gaps()} == {0}  # an answer other than 202, 404 or 422 counts nothing
    assert ledger.STATS.asked[(HOOK, "failed")] == 2
    del scene.source.redeliver
    scene.later()
    assert sorted(row[3] for row in scene.gaps()) == [1, 1]
    assert {row[0] for row in scene.gaps()} == {attempt.delivery.delivery_id for attempt in lost}


def test_throttled_longer_than_three_reasks_loses_no_delivery(scene: Scene) -> None:
    """Finding 5 of Review 1: a rate limit for longer than `MAX_ASKS * REASK_SECONDS` uses up no ask."""
    lost = scene.push(drop=True)

    def throttled(attempt_id: int) -> int:
        raise listing.Failed("throttled")

    scene.source.redeliver = throttled  # type: ignore[method-assign]
    scene.run()
    for _ in range(4):
        scene.later(ledger.REASK_SECONDS + 1)
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 0, None)]
    del scene.source.redeliver
    scene.later()
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 1, "stored")]


def test_no_redelivery_follows_a_rate_limited_list_request(scene: Scene) -> None:
    scene.push(drop=True)
    scene.source.failure = "rate_limited"
    scene.run()
    assert ledger.STATS.asked == {}
    scene.source.failure = None
    scene.push(drop=True, after="b" * 40)
    scene.later()
    assert ledger.STATS.asked == {(HOOK, "asked"): 2}


def test_the_ledger_sends_nothing_below_the_budget_floor(scene: Scene) -> None:
    """Finding 6 of Review 1: the ledger is the lowest-priority user of the App's own limit."""
    scene.push(drop=True)
    scene.source.left = ledger.BUDGET_FLOOR - 1
    scene.run()
    assert scene.source.pages == 0
    assert scene.health()["error"] == "throttled"
    assert ledger.STATS.asked == {}
    scene.source.left = ledger.BUDGET_FLOOR
    scene.later()
    assert scene.source.pages == 1
    assert ledger.STATS.asked == {(HOOK, "asked"): 1}
    scene.push(drop=True, after="b" * 40)
    calls = iter([ledger.BUDGET_FLOOR, ledger.BUDGET_FLOOR - 1])
    scene.source.budget = lambda now: next(calls)  # type: ignore[method-assign]
    scene.later(ledger.REASK_SECONDS + 1)
    assert ledger.STATS.asked[(HOOK, "throttled")] == 1  # the budget fell below the floor before the ask
    assert ledger.BUDGET_FLOOR == 1000 + 120 * (ledger.WALK_PAGES + ledger.REDELIVER_PER_PASS)


def test_the_reask_waits_reask_seconds(scene: Scene) -> None:
    """Finding 13 of Review 1: two passes 30 s apart ask once; the next ask follows `REASK_SECONDS` after."""
    scene.push(drop=True)
    scene.source.redeliver = lambda attempt_id: 202  # type: ignore[method-assign]  # accepted, never arrives
    scene.run()
    assert scene.gaps()[0][3] == 1
    scene.later()
    assert scene.gaps()[0][3] == 1
    scene.later(ledger.REASK_SECONDS - ledger.PASS_SECONDS + 1)
    assert scene.gaps()[0][3] == 2


def test_the_operator_route_shows_each_hook_and_the_newest_open_gaps(scene: Scene) -> None:
    scene.down = True
    lost = scene.push()
    scene.down = False
    scene.source.redeliver = lambda attempt_id: 500  # type: ignore[method-assign]
    scene.run()
    operator = admin(scene.watch)
    response = operator.browser.get("/v1/platform/github-mirror")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["truncated"] is False
    assert "newest_delivery_at" not in body
    [hook] = body["hooks"]
    assert hook["hook"] == HOOK
    assert hook["healthy"] is False
    assert hook["reasons"] == ["missing"]
    assert hook["open"] == {"failed": 1, "signature": 0}
    assert hook["walking"] is False
    [gap] = body["gaps"]
    assert gap["delivery_id"] == lost.delivery.delivery_id
    assert gap["event"] == "push"
    assert gap["asks"] == 0  # GitHub's 500 counts no ask
    assert gap["http_status"] == 0
    scene.push()
    scene.source.failure = "hook_missing"
    scene.later(ledger.COMPARED_SECONDS + 1)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.gh_hook_health SET import_reason = 'window', import_at = %s WHERE hook = %s",
            (scene.watch.hub.clock(), HOOK),
        )
    body = operator.browser.get("/v1/platform/github-mirror").json()
    assert body["hooks"][0]["error"]["code"] == "hook_missing"
    assert body["hooks"][0]["import"]["reason"] == "window"
    assert body["hooks"][0]["reasons"] == ["not_compared", "list_failed", "missing", "import"]
    assert "newest_delivery_at" in body


def test_a_hook_whose_list_never_answered_shows_no_comparison(scene: Scene) -> None:
    scene.source.failure = "unauthorized"
    scene.run()
    [hook] = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()["hooks"]
    assert hook["reasons"] == ["not_compared", "list_failed"]
    assert hook["error"]["code"] == "unauthorized"
    assert not {"compared_through", "compared_at", "listed_at"} & set(hook)


def test_the_route_is_for_platform_admins_only(watch: Watch) -> None:
    response = watch.member.browser.get("/v1/platform/github-mirror")
    assert response.status_code == 403


def test_the_route_lists_at_most_50_gaps_newest_first(scene: Scene) -> None:
    scene.source.redeliver = lambda attempt_id: 500  # type: ignore[method-assign]
    scene.down = True
    for index in range(store.MAX_GAPS + 1):
        scene.push(after=f"{index:040x}")
    scene.run()
    body = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()
    assert len(body["gaps"]) == store.MAX_GAPS
    assert body["truncated"] is True


def test_the_textfile_lines_show_the_health_and_the_counts(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.run()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="missing"}} 1' in lines
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="signature"}} 0' in lines
    assert f'agent_hub_github_hook_compared_age_seconds{{hook="{HOOK}"}} 0' in lines
    assert f'agent_hub_github_hook_open_gaps{{hook="{HOOK}",reason="failed"}} 1' in lines
    assert f'agent_hub_github_delivery_gaps_total{{hook="{HOOK}",reason="failed"}} 1' in lines
    assert f'agent_hub_github_redeliveries_total{{hook="{HOOK}",outcome="asked"}} 1' in lines
    assert f'agent_hub_github_delivery_lists_total{{hook="{HOOK}",outcome="ok"}} 1' in lines
    scene.later()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    assert f'agent_hub_github_delivery_gaps_closed_total{{hook="{HOOK}",closed_by="stored"}} 1' in lines
    assert f'agent_hub_github_redelivery_seconds_count{{hook="{HOOK}"}} 1' in lines
    assert f'agent_hub_github_redelivery_seconds_max{{hook="{HOOK}"}} 0' in lines  # asked and stored in one pass
    assert lost.delivery.delivery_id not in "\n".join(lines)


def test_the_job_runs_only_while_the_switch_is_on(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.push(drop=True)
    monkeypatch.setattr(sources, "of", lambda config: [scene.source])
    hub = scene.watch.hub.app.state.hub
    off = SimpleNamespace(config=SimpleNamespace(features=Switches("prd")), pool=hub.pool, clock=hub.clock)
    ledger.run_job(off)
    assert scene.source.pages == 0
    assert scene.health() == {}
    on = SimpleNamespace(
        config=SimpleNamespace(features=Switches("prd", frozenset({GITHUB_DELIVERY_LEDGER}))),
        pool=hub.pool,
        clock=hub.clock,
    )
    ledger.run_job(on)
    assert scene.source.pages == 1
    assert scene.health()["open_failed"] == 1
    assert [job.name for job in jobs.JOBS] == ["deliveryledger.compare"]
    assert jobs.JOBS[0].interval_seconds == ledger.PASS_SECONDS


def test_the_open_counts_follow_every_close(scene: Scene) -> None:
    scene.down = True
    scene.push()
    scene.down = False
    scene.push(after="b" * 40, secret=b"\x01" * 32)
    scene.watch.hub.clock.advance(1)
    scene.run()
    assert (scene.health()["open_failed"], scene.health()["open_signature"]) == (1, 1)
    scene.watch.hub.clock.advance(ledger.WINDOW_SECONDS)
    scene.run()
    assert (scene.health()["open_failed"], scene.health()["open_signature"]) == (0, 0)
    assert sorted(row[1:] for row in scene.gaps()) == [("failed", 0, 1, "stored"), ("signature", 401, 0, "expired")]


def test_the_health_lines_show_only_the_hooks_compared_now(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 8 of Review 1: with the switch off, or for the row of a source the hub no longer has, no health line
    raises an alarm for good."""
    scene.push(drop=True)
    scene.source.redeliver = lambda attempt_id: 500  # type: ignore[method-assign]
    scene.run()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        shown = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
        gone = ledger.lines(connection, scene.watch.hub.clock(), frozenset({"app:1"}))
        off = ledger.lines(connection, scene.watch.hub.clock(), frozenset())
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="missing"}} 1' in shown
    for found in (gone, off):
        assert not [line for line in found if line.startswith(("agent_hub_github_hook_", ledger.OPEN_NAME))]
        assert f"# TYPE {ledger.UNHEALTHY_NAME} gauge" in found
    monkeypatch.setattr(sources, "of", lambda config: [scene.source])
    on = SimpleNamespace(features=Switches("prd", frozenset({GITHUB_DELIVERY_LEDGER})))
    assert ledger.current_hooks(on) == frozenset({HOOK})
    assert ledger.current_hooks(SimpleNamespace(features=Switches("prd"))) == frozenset()


def test_a_wrong_secret_backlog_above_the_bound_asks_for_an_import(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 7 of Review 1: once the secret works again, more than `MAX_MISSING` open `signature` gaps are imported
    again instead of redelivered."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    for index in range(4):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    scene.run()
    assert scene.health()["open_signature"] == 4
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert scene.health()["import_reason"] == "missing"
    assert scene.health()["open_signature"] == 0
    assert {row[4] for row in scene.gaps()} == {"import"}
    assert ledger.STATS.asked == {}
    assert "import" in scene.reasons()


def test_a_wrong_secret_backlog_at_the_bound_is_redelivered(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    for index in range(3):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert scene.health()["import_reason"] is None
    assert ledger.STATS.asked == {(HOOK, "asked"): ledger.REDELIVER_PER_PASS}


def test_an_import_shows_for_import_seconds_and_then_clears(scene: Scene) -> None:
    """Finding 14 of Review 1: the hook is not shown healthy while an import is unconsumed; the reader's reconciliation
    consumes it until S3, and the walk after `IMPORT_SECONDS` clears the record, so no alarm stays."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(4 * 86_400)
    scene.run()
    assert scene.health()["import_reason"] == "window"
    assert scene.reasons() == ["import"]
    scene.later(ledger.IMPORT_SECONDS - ledger.PASS_SECONDS)
    assert scene.reasons() == ["import"]
    scene.later(ledger.PASS_SECONDS)
    assert scene.reasons() == []
    assert scene.health()["import_reason"] is None
