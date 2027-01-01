"""U-HUB-delivery-ledger (ADR-2032 package S1a, W3 of ADR-1937): the list of deliveries compared, and hook health.

The App webhook of the GitHub double (`agent_doubles.github.hookdeliveries`) posts its deliveries to the hub's real
webhook route in process and lists every attempt as GitHub does; the ledger reads that list through `DoubleSource`
and writes `hub.gh_hook_health` and `hub.gh_delivery_gap`. Each case of the plan's section 5.2 that S1a covers is one
test: a delivery that never comes (found and shown, closed once it arrives), one refused for its size or its owner, the
hook that fails every delivery, a wrong secret, a delivery listed late (inside and beyond the margin, and during a long
walk), the hub that was down, the hub that was down for more than three days, more than 2 000 missing in one walk. The
operator's route, the textfile with its expected hooks, the lease, the App's budget, a failed list request and the
switch are tested here too. Every pass is `ledger.pass_hook` as the job runs it; the hub's clock is the test's, and the
double's source states its budget reading explicitly (`DoubleSource.left`).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.hookdeliveries import HookLedger
from agent_hub.automerge import asked
from agent_hub.deliveryledger import contents, jobs, ledger, listing, redelivery, sources, store
from agent_hub.features import (
    FEATURES,
    GITHUB_DELIVERY_LEDGER,
    GITHUB_MIRROR,
    GITHUB_MIRROR_CHECKS_MODEL,
    Switches,
)
from agent_hub.ghmirror import figures, projector, rebuild
from agent_hub.ghmirror import store as mirror_store
from tests.platform.hub.monitoring import test_delivery_ledger_timing as ledger_timing
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import NO_CONTRACT, PATH, create, repo, secret_of

APP_ID = 6080269
HOOK = f"app:{APP_ID}"
SHA = "a" * 40
ADDRESS = "https://hub.invalid" + PATH
"""This hub's public webhook address in the scene; the double's App webhook posts there."""
READING = 5000
"""The App budget the double's source states unless a test states another (`DoubleSource.left`)."""


@dataclass
class DoubleSource:
    """The double's App webhook as a `listing.Source` (its own list, in process)."""

    hooks: HookLedger
    now: Callable[[], int]
    pages: int = 0
    failure: str | None = None
    left: int | None = READING
    """The App budget `budget` answers (None: no reading)."""
    refuse_cursor: bool = False
    """While set, GitHub refuses every cursor (`422`)."""
    on_page: Callable[[], None] | None = None
    """Called before each list answer (a slow GitHub, another process)."""
    kind: str = "app"
    hook: str = HOOK
    sink: Callable[[str, Mapping[str, str], bytes], int] | None = None
    """Where a redelivery posts (the hub's route in process, `Scene.sink`)."""
    redeliveries: list[int] = field(default_factory=list)
    """The attempts whose redelivery was asked (S1c)."""
    redelivery_failure: str | None = None
    """While set, every redelivery fails with this code before an answer (`listing.Failed`)."""
    answer_headers: dict[str, str] = field(default_factory=dict)
    """The headers of GitHub's answers to a redelivery (`Retry-After`, the rate headers), lower case."""
    identity: str = HOOK
    """The identity GitHub counts the source's requests against (S1c)."""
    address_reads: int = 0
    """The reads of the webhook's address (`GET /app/hook/config`)."""
    address_failure: str | None = None
    """While set, every read of the webhook's address fails with this code."""

    reads: list[int] = field(default_factory=list)
    """The attempts whose content was read (ADR-2032, amendment of 2026-12-31)."""
    content_failure: str | None = None
    """While set, every read of a content fails with this code (`listing.Failed`)."""
    content_status: int | None = None
    """While set, GitHub answers every read of a content with this status and `answer_headers`."""
    content_change: Callable[[dict[str, Any]], Any] | None = None
    """Changes what GitHub answers to a read of a content."""
    on_content: Callable[[], object] | None = None
    """Called before each answer to a read of a content (another process)."""

    def content(self, attempt_id: int) -> tuple[listing.Answered, bytes]:
        self.reads.append(attempt_id)
        if self.content_failure is not None:
            raise listing.Failed(self.content_failure)
        if self.on_content is not None:
            self.on_content()
        found: Any = self.hooks.content(APP_ID, attempt_id, self.now())
        status = self.content_status or (404 if found is None else 200)
        if status != 200:
            return listing.answered(status, self.answer_headers, float(self.now())), b"{}"
        if self.content_change is not None:
            found = self.content_change(found)
        return listing.answered(200, {}, float(self.now())), json.dumps(found).encode()

    def redeliver(self, attempt_id: int) -> listing.Answered:
        self.redeliveries.append(attempt_id)
        if self.redelivery_failure is not None:
            raise listing.Failed(self.redelivery_failure)
        assert self.sink is not None
        status = self.hooks.redeliver(APP_ID, attempt_id, sink=self.sink, now=self.now())
        return listing.answered(status, self.answer_headers, float(self.now()))

    def address(self) -> str | None:
        self.address_reads += 1
        if self.address_failure is not None:
            raise listing.Failed(self.address_failure)
        found = self.hooks.hook(APP_ID)
        return None if found is None else found.url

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
        self.hooks.configure(APP_ID, ADDRESS, self.secret)
        self.source = DoubleSource(self.hooks, self.now, sink=self.sink)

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

    def arrive(self, attempt: Any, secret: bytes | None = None) -> int:
        """The delivery of `attempt` reaches the route after all: a person's redelivery from GitHub's list (GitHub
        does not deliver a failed delivery again by itself)."""
        delivery = attempt.delivery
        if secret is not None:
            delivery = gh.deliver(
                "push", json.loads(attempt.delivery.body), secret, delivery_id=attempt.delivery.delivery_id
            )
        return self.sink("", delivery.headers, delivery.body)

    redeliver: bool = False
    """Whether the passes ask for redeliveries (the switch `github_delivery_redelivery`, S1c)."""
    address: str = ADDRESS
    """This hub's public webhook address as the job names it (`sources.webhook_address`, S1c)."""

    def run(self) -> bool:
        context = self.watch.hub.app.state.hub
        return ledger.pass_hook(
            context.pool, self.source, self.watch.hub.clock, redeliver=self.redeliver, address=self.address
        )

    def later(self, seconds: float = ledger.PASS_SECONDS) -> bool:
        self.watch.hub.clock.advance(seconds)
        return self.run()

    def health(self) -> dict[str, Any]:
        names = (
            "compared_through",
            "compared_at",
            "swept_through",
            "walk_cursor",
            "walk_missing",
            "walk_accepted_at",
            "first_floor",
            "error",
            "import_reason",
            "import_since",
            "import_before",
            "unlisted_until",
            "open_failed",
            "open_signature",
            "open_unstored",
            "lease_until",
            "budget_unknown",
            "stored_seq",
        )
        rows = self.watch.desk.rows(f"SELECT {', '.join(names)} FROM hub.gh_hook_health WHERE hook = %s", HOOK)
        return dict(zip(names, rows[0], strict=True)) if rows else {}

    def gaps(self) -> list[tuple[Any, ...]]:
        """`(delivery_id, reason, http_status, closed_by)` of every gap, oldest first."""
        return [
            tuple(row)
            for row in self.watch.desk.rows(
                "SELECT delivery_id, reason, http_status, closed_by FROM hub.gh_delivery_gap"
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
    """The process's counts and what it knows of the hooks, fresh for each test (not by `monkeypatch`, whose `undo` some
    tests call themselves)."""
    previous, armed, read = ledger.STATS, redelivery.ARMED, contents.READ
    ledger.STATS, redelivery.ARMED, contents.READ = ledger.Stats(), set(), {}
    yield ledger.STATS
    ledger.STATS, redelivery.ARMED, contents.READ = previous, armed, read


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
    assert health["swept_through"] == health["compared_through"]  # a hook's first walk is a sweep
    assert health["walk_cursor"] is None
    assert health["walk_accepted_at"] is None  # kept only while a walk goes on
    assert health["lease_until"] is None
    assert health["budget_unknown"] is False
    assert scene.gaps() == []
    assert scene.reasons() == []
    assert scene.source.pages == 1


def test_a_delivery_that_never_comes_is_found_shown_and_closed_once_it_arrives(scene: Scene) -> None:
    """Plan 5.2 "never comes": GitHub tried and failed; the list names it within the comparison's bound and the gap
    stays open - S1a asks for nothing - until the delivery arrives through a person's redelivery, or it expires."""
    lost = scene.push(drop=True)
    assert scene.stored() == 0
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert scene.reasons() == ["missing"]
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]  # nothing is asked: it stays open
    assert scene.stored() == 0
    assert scene.arrive(lost) == 200
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert scene.reasons() == []
    assert scene.health()["open_failed"] == 0
    assert ledger.STATS.closed == {(HOOK, "stored"): 1}


def test_a_gap_and_its_closing_ask_what_the_pull_request_pages_show(scene: Scene) -> None:
    """A lost delivery is a sign against the proofs of a head (`agent_hub.automerge.heads`), so the stored answers that
    rest on them are asked for after the commit (`agent_hub.automerge.asked`); a pass that finds none asks for none."""
    every = ((asked.EVERY,), frozenset[UUID]())
    lost = scene.push(drop=True)
    asked.ASKED.clear()
    scene.run()
    assert (asked.ASKED.take(), asked.ASKED.take()) == (every, None)
    scene.later()
    assert asked.ASKED.take() is None
    scene.arrive(lost)
    asked.ASKED.clear()
    scene.later()
    assert (asked.ASKED.take(), asked.ASKED.take()) == (every, None)


def test_the_cursor_of_the_stored_deliveries_passes_only_settled_ones(scene: Scene) -> None:
    """A delivery that arrived within `SETTLE_SECONDS` is read again by the next pass: one committed out of the order
    of its `seq` is never passed over."""
    scene.push()
    scene.run()
    first = scene.health()["stored_seq"]
    lost = scene.push(drop=True)
    scene.later()
    scene.arrive(lost)
    newest = int(scene.watch.desk.rows("SELECT max(seq) FROM hub.github_delivery_raw")[0][0])
    scene.later()
    assert scene.gaps()[0][3] == "stored"
    assert scene.health()["stored_seq"] == first  # the arrival is younger than `SETTLE_SECONDS`
    scene.later(ledger.SETTLE_SECONDS)
    assert scene.health()["stored_seq"] == newest


def test_the_closing_reads_the_stored_deliveries_in_batches(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "STORED_BATCH", 2)
    scene.push()
    scene.run()
    lost = [scene.push(drop=True, after=f"{index:040x}") for index in range(1, 6)]
    scene.later()
    for attempt in lost:
        scene.arrive(attempt)
    scene.later(ledger.SETTLE_SECONDS + 1)
    assert {row[3] for row in scene.gaps()} == {"stored"}


def test_a_delivery_refused_for_its_size_or_its_owner_is_settled(scene: Scene) -> None:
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
    assert gaps[large.delivery.delivery_id] == (large.delivery.delivery_id, "size", 413, "settled")
    assert gaps[foreign.delivery.delivery_id] == (foreign.delivery.delivery_id, "owner", 403, "settled")
    assert scene.reasons() == []
    assert ledger.STATS.closed == {(HOOK, "settled"): 2}  # counted as closed `settled` as they open


def test_a_hook_that_fails_every_delivery_is_unhealthy_until_its_gaps_expire(scene: Scene) -> None:
    """Plan 5.2 "the hook is silent", the part the list shows: GitHub sends and fails; the gaps close `expired` after
    GitHub's three days, which the alarm `agent-hub-github-deliveries-lost` names."""
    scene.down = True
    lost = scene.push()
    assert lost.status_code == 0
    scene.run()
    assert scene.reasons() == ["missing"]
    scene.later(ledger.WINDOW_SECONDS)
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "expired")]
    assert scene.reasons() == []
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}


def test_a_wrong_secret_raises_the_reason_until_the_delivery_arrives(scene: Scene) -> None:
    """Plan 5.2 "the hook has a wrong secret": refused `401`, unhealthy at the next pass."""
    refused = scene.push(secret=b"\x01" * 32)
    assert refused.status_code == 401
    scene.run()
    assert scene.gaps() == [(refused.delivery.delivery_id, "signature", 401, None)]
    assert scene.reasons() == ["signature"]
    assert scene.arrive(refused, scene.secret) == 200  # sent again with the right secret
    scene.later()
    assert scene.gaps() == [(refused.delivery.delivery_id, "signature", 401, "stored")]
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
    ("listed_after", "beyond"),
    [(90, False), (300, False), (540, False), (570, False), (990, True)],  # inside the 600 s margin; beyond 930 s
)
def test_a_delivery_listed_late_is_compared_inside_the_margin_and_counted_beyond_it(
    scene: Scene, listed_after: int, beyond: bool
) -> None:
    """GitHub lists a delivery `listed_after` seconds after it sent it, while the hook keeps sending: a sweep compares
    it within `LATE_SECONDS`, and a walk that is no sweep counts nothing below its floor of `RECENT_SECONDS`; beyond the
    sweep's reach the sweep's last page still holds it below the floor, and its gap counts as `beyond_margin`, the
    measurement of the margin (finding 1 of the third pass: delays inside the margin count nothing)."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(1)
    late = scene.push(drop=True, listed=False)
    _passes_with_traffic(scene, listed_after, 1000)
    assert scene.gaps() == []
    scene.hooks.publish(APP_ID)
    _passes_with_traffic(scene, ledger.SWEEP_SECONDS + ledger.PASS_SECONDS, 2000)
    assert [row[0] for row in scene.gaps()] == [late.delivery.delivery_id]
    assert ledger.STATS.beyond == ({(HOOK, "failed"): 1} if beyond else {})
    assert ledger.SWEEP_REACH_SECONDS == ledger.LATE_SECONDS + ledger.SWEEP_SECONDS + ledger.PASS_SECONDS


@pytest.mark.parametrize("stop", [1500, 100])
def test_a_delivery_listed_late_during_a_long_walk_is_found_by_the_next_sweep(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, stop: int
) -> None:
    """Defect 2 of Review 1's second pass: a hub stop of `stop` deliveries, one a second, 20 a page and one page a
    pass, so the sweep that walks back over the stop lasts many passes; one delivery sent 75 s before the stop ended and
    listed 285 s late, after that walk passed its place. The walk after it reaches only `RECENT_SECONDS` below the
    sweep's newest delivery, and a later sweep only `SWEEP_REACH_SECONDS` below a newest delivery that moved on; the
    sweep reaches `LATE_SECONDS` below what the last complete sweep covered (`swept_through`) and compares it as an
    ordinary gap, not below a floor (`beyond_margin`). The slots are an hour here, so the walk after the long one is no
    sweep. 100 is the short walk's control."""
    monkeypatch.setattr(listing, "PER_PAGE", 20)
    monkeypatch.setattr(ledger, "WALK_PAGES", 1)
    monkeypatch.setattr(ledger, "SWEEP_SECONDS", 3600)
    scene.push()
    scene.run()
    scene.down = True
    late = None
    for index in range(stop):
        scene.watch.hub.clock.advance(1)
        if index == stop - 75:
            late = scene.push(drop=True, listed=False, after=f"{index:040x}")
        else:
            scene.push(after=f"{index:040x}")
    scene.down = False
    assert late is not None
    for index in range(3 * stop // 20 + 160):
        scene.watch.hub.clock.advance(ledger.PASS_SECONDS)
        scene.push(after=f"{100_000 + index:040x}")
        if index == 6:
            scene.hooks.publish(APP_ID)  # 75 + 7 x 30 = 285 s after it was sent
        scene.run()
    assert late.delivery.delivery_id in {row[0] for row in scene.gaps()}
    assert ledger.STATS.beyond == {}


def test_a_hook_s_first_walk_starts_at_the_newest_stored_delivery(scene: Scene) -> None:
    """What GitHub lists below the newest stored delivery less `LATE_SECONDS` is not compared by a hook's first walk;
    with nothing stored, the walk starts at the pass less `LATE_SECONDS`."""
    old = scene.push(drop=True)
    scene.watch.hub.clock.advance(ledger.LATE_SECONDS + 1)
    near = scene.push(drop=True)
    scene.watch.hub.clock.advance(ledger.LATE_SECONDS - 10)
    scene.push()  # stored: the newest stored delivery
    scene.run()
    assert [row[0] for row in scene.gaps()] == [near.delivery.delivery_id]
    assert old.delivery.delivery_id not in {row[0] for row in scene.gaps()}
    assert ledger.STATS.beyond == {}  # a first walk counts nothing below its floor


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
    for _ in range(6):  # until a walk ends (every delivery sits at one time, so each walk reads every page)
        scene.later()
        if scene.health()["walk_cursor"] is None:
            break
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


def test_the_hub_that_was_down_walks_back_and_finds_every_missed_delivery(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan 5.2 "the hub was down": the walk goes back to the last compared delivery over several passes; nothing is
    compared before it ends; every missed delivery is a gap, closed as it arrives."""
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
    for _ in range(6):  # until a walk ends (every delivery sits at one time, so each walk reads every page)
        scene.later()
        if scene.health()["walk_cursor"] is None:
            break
    assert scene.health()["walk_cursor"] is None
    assert {row[0] for row in scene.gaps()} == {attempt.delivery.delivery_id for attempt in lost}
    assert scene.health()["open_failed"] == 250
    monkeypatch.setattr(ledger, "WALK_PAGES", 12)  # a walk in one pass again
    for attempt in lost:
        scene.arrive(attempt)
    scene.later(ledger.SETTLE_SECONDS + 1)
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"stored"}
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
    assert scene.gaps() == [(missed.delivery.delivery_id, "failed", 0, "import")]
    assert ledger.STATS.closed == {(HOOK, "import"): 1}
    # what GitHub no longer lists can be lost without a gap: that stays recorded after the import is no longer shown
    until = scene.watch.hub.clock()
    assert scene.health()["unlisted_until"] == until
    scene.later(ledger.IMPORT_SECONDS + 1)
    scene.later()
    assert (scene.health()["import_reason"], scene.health()["unlisted_until"]) == (None, until)


def test_a_gap_names_the_repository_of_its_delivery(scene: Scene) -> None:
    scene.push()
    scene.run()
    assert scene.health()["unlisted_until"] is None
    lost = scene.push(drop=True)
    scene.later()
    rows = scene.watch.desk.rows("SELECT delivery_id, repository_id FROM hub.gh_delivery_gap")
    assert [tuple(row) for row in rows] == [(lost.delivery.delivery_id, lost.repository_id)]
    assert lost.repository_id is not None


def test_more_than_2000_missing_in_one_walk_asks_for_an_import(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan 5.2: "with 2 001 missing, expect an import"."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(ledger.MAX_MISSING + 1):
        scene.push(drop=True, after=f"{index:040x}")
    scene.run()
    health = scene.health()
    assert health["import_reason"] == "missing"
    assert health["open_failed"] == 0
    assert {row[3] for row in scene.gaps()} == {"import"}
    assert len(scene.gaps()) == ledger.MAX_MISSING + 1


def test_exactly_2000_missing_stay_open_gaps(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(ledger.MAX_MISSING):
        scene.push(drop=True, after=f"{index:040x}")
    scene.run()
    assert scene.health()["import_reason"] is None
    assert scene.health()["open_failed"] == ledger.MAX_MISSING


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
    """No request after `DEADLINE_SECONDS`, the walk goes on in the next pass."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 10)
    scene.push()
    scene.run()
    scene.down = True
    for index in range(1, 451):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(25)  # GitHub answers each page in 25 s
    pages = scene.source.pages
    scene.later()
    assert scene.source.pages - pages == 3  # sent at 0, 25 and 50 s; none at 75 s
    health = scene.health()
    assert health["walk_cursor"] is not None
    assert health["lease_until"] is None
    scene.source.on_page = None
    for _ in range(6):  # until a walk ends (every delivery sits at one time, so each walk reads every page)
        scene.later()
        if scene.health()["walk_cursor"] is None:
            break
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
    """The lease has an owner; a second process that claims the hook after the lease ran out keeps it, and the first
    pass's later writes do not land."""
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


def test_a_pass_whose_lease_ran_out_writes_nothing_more(scene: Scene) -> None:
    """Finding 11 of the third pass: a pass whose lease ran out while GitHub answered - nobody else claimed the hook -
    writes nothing more (`store.HOLD` checks the lease's end, not only its holder)."""
    lost = scene.push(drop=True)
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(ledger.LEASE_SECONDS + 1)
    assert scene.run()
    assert scene.gaps() == []  # the page's comparison did not land
    assert ledger.STATS.opened == {}
    scene.source.on_page = None
    scene.later()
    assert [row[0] for row in scene.gaps()] == [lost.delivery.delivery_id]


def test_the_count_of_missing_deliveries_is_kept_across_the_passes_of_a_walk(scene: Scene) -> None:
    """Finding 12 of the third pass: 2 001 missing deliveries take two passes of `WALK_PAGES` pages; the walk's count
    goes on in the second pass, so the import follows."""
    for index in range(ledger.MAX_MISSING + 1):
        scene.push(drop=True, after=f"{index:040x}")
    scene.run()
    health = scene.health()
    assert health["walk_cursor"] is not None
    assert health["walk_missing"] == ledger.WALK_PAGES * listing.PER_PAGE
    assert health["import_reason"] is None
    scene.later()
    health = scene.health()
    assert health["walk_cursor"] is None
    assert health["import_reason"] == "missing"
    assert {row[3] for row in scene.gaps()} == {"import"}


def test_an_import_closes_only_the_gaps_its_walk_listed(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 13 of the third pass: the open `failed` gaps of earlier walks stay open at an import."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    earlier = scene.push(drop=True)
    scene.run()
    scene.watch.hub.clock.advance(1)
    for index in range(4):
        scene.push(drop=True, after=f"{index:040x}")
    scene.later()
    assert scene.health()["import_reason"] == "missing"
    gaps = {row[0]: row[3] for row in scene.gaps()}
    assert gaps.pop(earlier.delivery.delivery_id) is None  # listed before the walk that asked for the import
    assert set(gaps.values()) == {"import"}
    assert scene.health()["open_failed"] == 1


def test_an_attempt_older_than_github_s_three_days_is_never_compared(scene: Scene) -> None:
    """Finding 14 of the third pass: the hub's own filter of GitHub's three days, with a list that still names an older
    attempt (the double's list is cut here two days later than GitHub's)."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(10)
    old = scene.push(drop=True)
    scene.watch.hub.clock.advance(4 * 86_400)
    scene.source.now = lambda: scene.now() - 2 * 86_400
    scene.run()
    assert scene.health()["import_reason"] == "window"
    assert old.delivery.delivery_id not in {row[0] for row in scene.gaps()}
    assert scene.gaps() == []


def test_the_ledger_sends_nothing_below_the_budget_floor(scene: Scene) -> None:
    """The ledger is the lowest-priority user of the App's own limit."""
    scene.push(drop=True)
    scene.source.left = ledger.BUDGET_FLOOR - 1
    scene.run()
    assert scene.source.pages == 0
    assert scene.health()["error"] == "throttled"
    scene.source.left = ledger.BUDGET_FLOOR
    scene.later()
    assert scene.source.pages == 1
    assert scene.health()["error"] is None
    assert ledger.BUDGET_FLOOR == 5 * 200


def test_without_a_budget_reading_a_pass_reads_its_pages_and_the_row_records_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No reading slows no walk: a pass reads up to `WALK_PAGES` pages, the row records the missing reading, and it is
    no reason of an unhealthy hook."""
    monkeypatch.setattr(listing, "PER_PAGE", 20)
    monkeypatch.setattr(ledger, "WALK_PAGES", 3)
    scene.push()
    scene.run()
    scene.down = True
    for index in range(1, 61):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.source.left = None
    pages = scene.source.pages
    scene.later()
    assert scene.source.pages - pages == 3
    assert scene.health()["walk_cursor"] is not None
    assert scene.health()["budget_unknown"] is True
    assert scene.reasons() == ["missing"]
    scene.source.failure = "unreachable"
    scene.later()
    assert scene.health()["budget_unknown"] is True  # also a failed list request records it
    scene.source.failure = None
    pages = scene.source.pages
    scene.later()
    assert scene.source.pages - pages == 1  # the walk ends
    assert scene.health()["walk_cursor"] is None
    assert scene.health()["budget_unknown"] is True  # and the end of a walk
    scene.source.left = READING
    scene.later()
    assert scene.health()["budget_unknown"] is False


def test_the_ledger_s_own_bound_stands_in_for_a_missing_reading(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a reading the ledger sends `OWN_PER_HOUR` requests in any 60 minutes, those sent with a reading counted
    too: at the bound the walk is kept, the hook shows `throttled`, and it goes on as the hour rolls or at once with a
    reading."""
    monkeypatch.setattr(listing, "PER_PAGE", 20)
    monkeypatch.setattr(ledger, "OWN_PER_HOUR", 3)
    scene.push()
    scene.run()  # the first request, with a reading
    scene.down = True
    for index in range(1, 101):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.source.left = None
    scene.later()
    assert scene.source.pages == 3
    health = scene.health()
    assert (health["error"], health["walk_cursor"] is not None, health["walk_missing"]) == ("throttled", True, 40)
    assert "list_failed" in scene.reasons()
    scene.later(3600 - ledger.PASS_SECONDS - 1)
    assert scene.source.pages == 3  # a second early
    scene.later(1)
    assert scene.source.pages == 4  # the first request is an hour old: room for one more
    assert scene.health()["error"] == "throttled"
    scene.source.left = READING  # with a reading the floor decides alone
    scene.later()
    assert scene.source.pages > 4
    health = scene.health()
    assert (health["error"], health["walk_cursor"], health["open_failed"]) == (None, None, 100)


def test_a_job_that_changes_hands_sends_no_more_than_the_distance_of_its_passes_allows(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a reading, a walk that never ends and a new holder every 5 seconds for 10 minutes, each with a count of
    its own that begins at zero while the last one's is at its bound: a pass begins only once the hook rested after the
    last one, whoever ran it, so the 120 holders send what one process alone would have sent."""
    monkeypatch.setattr(listing, "PER_PAGE", 1)
    monkeypatch.setattr(ledger, "WALK_PAGES", 2)
    monkeypatch.setattr(ledger, "OWN_PER_HOUR", 2)
    monkeypatch.setattr(sources, "of", lambda config: [scene.source])
    hub = scene.watch.hub.app.state.hub
    on = SimpleNamespace(
        config=SimpleNamespace(features=Switches("prd", frozenset({GITHUB_DELIVERY_LEDGER}))),
        pool=hub.pool,
        clock=hub.clock,
    )
    scene.push()
    ledger.run_job(on)
    scene.down = True
    for index in range(1, 61):
        scene.push(after=f"{index:040x}")
    scene.source.left = None
    before, at_the_bound = scene.source.pages, 0
    for _ in range(120):
        scene.watch.hub.clock.advance(5)
        ledger.STATS = ledger.Stats()  # the next holder
        ledger.run_job(on)
        at_the_bound += ledger.STATS.sent_within_hour(HOOK, hub.clock()) == ledger.OWN_PER_HOUR
    assert scene.health()["walk_cursor"] is not None  # there was always more to list
    assert (at_the_bound, scene.source.pages - before) == (20, 40)
    scene.watch.hub.clock.advance(-10)  # a clock set back keeps no hook from being compared
    ledger.STATS = ledger.Stats()
    ledger.run_job(on)
    assert scene.source.pages - before == 42


def test_the_own_requests_are_counted_per_identity_and_forgotten_after_an_hour(stats: ledger.Stats) -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    assert stats.sent_within_hour(HOOK, now) == 0
    stats.sending(HOOK, now)
    stats.sending(HOOK, now + timedelta(minutes=30))
    stats.sending("app:1", now + timedelta(minutes=30))
    assert stats.sent_within_hour(HOOK, now + timedelta(minutes=59, seconds=59)) == 2
    assert stats.sent_within_hour(HOOK, now + timedelta(minutes=60)) == 1
    assert stats.sent_within_hour(HOOK, now + timedelta(minutes=90)) == 0
    assert (len(stats.sent[HOOK]), len(stats.sent["app:1"])) == (0, 1)


def test_with_a_reading_the_own_requests_older_than_an_hour_are_forgotten_too(scene: Scene) -> None:
    """With a reading no pass asks for the count of the last hour (`_Pass.budget`), so sending itself keeps it to the
    last 60 minutes: passes over two and a half hours leave only the requests of the last one."""
    assert scene.source.left == READING
    scene.push()
    sent = []
    for _ in range(16):
        scene.later(600)
        sent.append(scene.watch.hub.clock())
    assert scene.source.pages == 16  # each pass sent one request
    assert list(ledger.STATS.sent[HOOK]) == sent[-6:]  # the one exactly an hour old is gone


def test_the_operator_route_shows_each_hook_and_the_newest_open_gaps(scene: Scene) -> None:
    scene.down = True
    lost = scene.push()
    scene.down = False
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
    assert hook["open"] == {"failed": 1, "signature": 0, "unstored": 0}
    assert hook["walking"] is False
    [gap] = body["gaps"]
    assert gap["delivery_id"] == lost.delivery.delivery_id
    assert gap["event"] == "push"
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
    scene.down = True
    for index in range(store.MAX_GAPS + 1):
        scene.push(after=f"{index:040x}")
    scene.run()
    body = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()
    assert len(body["gaps"]) == store.MAX_GAPS
    assert body["truncated"] is True


def test_the_operator_route_reads_by_key_and_only_bounded_tables(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """The plans of the route's statements on a share of the volume its timing test measures (`ledger_timing.SHARE`),
    and its answer there: every hook, the newest gaps and that older ones are left out."""
    ledger_timing._seed_a_share(watch, owner)
    with watch.hub.app.state.hub.pool.connection() as connection:
        ledger_timing._route_plans(connection)
    response = admin(watch).browser.get("/v1/platform/github-mirror")
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["hooks"]) == ledger_timing.HOOKS
    assert len(body["gaps"]) == store.MAX_GAPS
    assert body["truncated"] is True
    assert body["mirror"]["behind"] == ledger_timing.RAW // ledger_timing.SHARE  # the projector has read none of them


def test_the_route_shows_the_mirror_s_figures_while_its_switch_is_on(scene: Scene) -> None:
    """ADR-2032 S3a: beside the ledger the route answers the mirror's figures (`figures.Figures.as_dict`), the state of
    a rebuild among them; the test hub has every switch on."""
    scene.push()
    scene.push(after="b" * 40)
    operator = admin(scene.watch)
    mirror = operator.browser.get("/v1/platform/github-mirror").json()["mirror"]
    assert mirror == {
        "position": 0,
        "behind": scene.stored(),
        "lag_seconds": 0.0,
        "deliveries": [],
        "deliveries_truncated": False,
        "ties": [],
        "reasons": [],
        "differences": [],
        "differences_found": [],
        "rebuild": "none",
    }
    assert scene.stored() == 2
    pool = scene.watch.hub.app.state.hub.pool
    with pool.connection() as connection:
        rebuild.request(connection, scene.watch.hub.clock())
    assert operator.browser.get("/v1/platform/github-mirror").json()["mirror"]["rebuild"] == "requested"
    with pool.connection() as connection:
        connection.execute(
            "UPDATE hub.gh_position SET seq = 2, rebuild_requested_at = NULL, replay_until = 2 WHERE name = 'projector'"
        )
        projector.count(connection, "skipped", "push", scene.watch.hub.clock(), by=2)  # the projector's COUNT
    mirror = operator.browser.get("/v1/platform/github-mirror").json()["mirror"]
    assert (mirror["position"], mirror["behind"], mirror["rebuild"]) == (2, 0, "replaying")
    assert mirror["deliveries"] == [{"outcome": "skipped", "name": "push", "count": 2}]


MIRROR_OFF = Switches("local", frozenset(FEATURES) - {GITHUB_MIRROR})


@pytest.mark.parametrize("switches", [MIRROR_OFF], ids=["mirror-off"])
def test_the_route_leaves_the_mirror_out_while_its_switch_is_off(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """While `github_mirror` is off the key is absent and no statement of the mirror runs; the ledger answers as
    before."""

    def refused(connection: Any, now: Any) -> None:
        raise AssertionError("a statement of the mirror ran while its switch is off")

    monkeypatch.setattr(figures, "measure", refused)
    scene.push()
    response = admin(scene.watch).browser.get("/v1/platform/github-mirror")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "mirror" not in body
    assert body["truncated"] is False


CHECKS_OFF = Switches("local", frozenset(FEATURES) - {GITHUB_MIRROR_CHECKS_MODEL})


@pytest.mark.parametrize("switches", [CHECKS_OFF], ids=["checks-off"])
def test_the_route_keeps_s4_s_recorded_values_after_the_checks_switch_goes_off(scene: Scene) -> None:
    """The switch `github_mirror_checks_model` decides what the projector takes, not what the route shows
    (contracts/changes/ADR-2032-S4.md): a tie and an open reason of a check run recorded while it was on stay in the
    answer's `mirror` after it went off, as long as `github_mirror` is on."""
    scene.push()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        now = scene.watch.hub.clock()
        subject = mirror_store.Subject("check_run", 1, 7, "invented-org", SHA)
        mirror_store.open_reason(connection, subject, "tie", 1, now)  # as the projector left it with the switch on
        projector.count(connection, "tie", "gh_check_run", now)
    response = admin(scene.watch).browser.get("/v1/platform/github-mirror")
    assert response.status_code == 200, response.text
    mirror = response.json()["mirror"]
    assert mirror["ties"] == [{"table": "gh_check_run", "count": 1}]
    assert mirror["reasons"] == [{"kind": "check_run", "cause": "tie", "count": 1}]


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
    assert f'agent_hub_github_delivery_lists_total{{hook="{HOOK}",outcome="ok"}} 1' in lines
    assert "# TYPE agent_hub_github_delivery_gaps_beyond_margin_total counter" in lines
    # finding 3 of the third pass: every counter of a compared hook from zero on, so an alarm sees its first increase
    for closed_by in store.CLOSED_BY:
        assert f'agent_hub_github_delivery_gaps_closed_total{{hook="{HOOK}",closed_by="{closed_by}"}} 0' in lines
    for reason in ("signature", "unstored"):
        assert f'agent_hub_github_delivery_gaps_total{{hook="{HOOK}",reason="{reason}"}} 0' in lines
        assert f'agent_hub_github_delivery_gaps_beyond_margin_total{{hook="{HOOK}",reason="{reason}"}} 0' in lines
    assert f'agent_hub_github_delivery_lists_total{{hook="{HOOK}",outcome="throttled"}} 0' in lines
    scene.arrive(lost)
    scene.later()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    assert f'agent_hub_github_delivery_gaps_closed_total{{hook="{HOOK}",closed_by="stored"}} 1' in lines
    assert f'agent_hub_github_delivery_gaps_closed_total{{hook="{HOOK}",closed_by="expired"}} 0' in lines
    assert lost.delivery.delivery_id not in "\n".join(lines)


def test_a_compared_hook_without_a_row_is_shown_not_compared(scene: Scene) -> None:
    """Finding 4 of the third pass: a hook the job compares now that has no row yet (its first pass has not run, or
    its claim failed) raises `not_compared` like an expected one, and its counters start at zero."""
    scene.push()
    scene.run()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK, "app:9"}))
    assert 'agent_hub_github_hook_unhealthy{hook="app:9",reason="not_compared"} 1' in lines
    assert 'agent_hub_github_hook_unhealthy{hook="app:9",reason="missing"} 0' in lines
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="not_compared"}} 0' in lines
    assert 'agent_hub_github_delivery_gaps_closed_total{hook="app:9",closed_by="expired"} 0' in lines


def test_an_expected_hook_that_is_not_compared_is_shown_not_compared(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 8 of Review 1's second pass: an App the hub is configured for whose hook is not compared now (a refused
    or unverified provider, an incomplete installation setting) shows `not_compared`; a hook that is no longer
    configured (retired) and every hook while the switch is off show nothing."""
    scene.push(drop=True)
    scene.run()
    clock = scene.watch.hub.clock()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        compared = ledger.lines(connection, clock, frozenset({HOOK}), frozenset({HOOK}))
        dropped = ledger.lines(connection, clock, frozenset(), frozenset({HOOK, "app:7"}))
        retired = ledger.lines(connection, clock, frozenset(), frozenset())
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="missing"}} 1' in compared
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="not_compared"}} 0' in compared
    for hook in (HOOK, "app:7"):
        assert f'agent_hub_github_hook_unhealthy{{hook="{hook}",reason="not_compared"}} 1' in dropped
        assert f'agent_hub_github_hook_unhealthy{{hook="{hook}",reason="missing"}} 0' in dropped
    assert not [line for line in retired if line.startswith(("agent_hub_github_hook_", ledger.OPEN_NAME))]
    assert f"# TYPE {ledger.UNHEALTHY_NAME} gauge" in retired
    monkeypatch.setattr(sources, "of", lambda config: [scene.source])
    monkeypatch.setattr(sources, "expected", lambda config: frozenset({HOOK, "app:7"}))
    on = SimpleNamespace(features=Switches("prd", frozenset({GITHUB_DELIVERY_LEDGER})))
    off = SimpleNamespace(features=Switches("prd"))
    assert ledger.current_hooks(on) == frozenset({HOOK})
    assert ledger.expected_hooks(on) == frozenset({HOOK, "app:7"})
    assert ledger.current_hooks(off) == frozenset()
    assert ledger.expected_hooks(off) == frozenset()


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
    lost = scene.push()
    scene.down = False
    scene.push(after="b" * 40, secret=b"\x01" * 32)
    scene.watch.hub.clock.advance(1)
    scene.run()
    assert (scene.health()["open_failed"], scene.health()["open_signature"]) == (1, 1)
    scene.arrive(lost)
    scene.later()
    assert (scene.health()["open_failed"], scene.health()["open_signature"]) == (0, 1)
    scene.watch.hub.clock.advance(ledger.WINDOW_SECONDS)
    scene.run()
    assert (scene.health()["open_failed"], scene.health()["open_signature"]) == (0, 0)
    assert sorted(row[1:] for row in scene.gaps()) == [("failed", 0, "stored"), ("signature", 401, "expired")]


def test_a_wrong_secret_backlog_above_the_bound_asks_for_an_import(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the secret works again, more than `MAX_MISSING` open `signature` gaps are imported again instead."""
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
    assert {row[3] for row in scene.gaps()} == {"import"}
    assert "import" in scene.reasons()


def test_a_wrong_secret_backlog_at_the_bound_stays_open(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    for index in range(3):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert scene.health()["import_reason"] is None
    assert scene.health()["open_signature"] == 3


def test_an_import_the_deadline_cuts_short_is_finished_by_the_next_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 2 of the third pass: the pass that asks for an import stops closing at its deadline; what is left stays
    recorded on the hook and the next pass closes it first."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(ledger.MAX_MISSING + 1):
        scene.push(drop=True, after=f"{index:040x}")
    last = (ledger.MAX_MISSING + 1 + listing.PER_PAGE - 1) // listing.PER_PAGE
    # the walk's last page is answered past the deadline: the walk ends, the import closes one batch and stops
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(
        ledger.DEADLINE_SECONDS + 1 if scene.source.pages == last else 0
    )
    scene.run()
    health = scene.health()
    assert health["import_reason"] == "missing"
    assert health["import_since"] is not None
    assert health["open_failed"] == ledger.MAX_MISSING + 1 - store.BATCH  # one batch before the deadline
    scene.source.on_page = None
    # delta review item 2: a failed delivery listed after the cut import's walk ended, before its resume, stays open
    scene.watch.hub.clock.advance(1)
    newer = scene.push(drop=True, after="f" * 40)
    status, body, link = scene.source.page(None)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        opened = ledger.compare_page(
            connection, HOOK, listing.parse_page(status, body, link).attempts[:1], scene.watch.hub.clock()
        )
    assert opened == ["failed"]
    scene.later()
    health = scene.health()
    assert (health["open_failed"], health["import_since"]) == (1, None)
    gaps = {row[0]: row[3] for row in scene.gaps()}
    assert gaps.pop(newer.delivery.delivery_id) is None
    assert set(gaps.values()) == {"import"}


def test_a_listed_answer_2xx_the_hub_does_not_hold_is_an_unstored_gap(scene: Scene) -> None:
    """Finding 5 of the third pass: the route answers `2XX` only after the delivery is stored, so a listed `2XX` the
    hub does not hold after `SETTLE_SECONDS` is a gap of its own reason; a younger one is held until a later walk."""
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(1)
    answered = scene.hooks.send(
        APP_ID,
        "push",
        gh.push(repo(), "refs/heads/main", "0" * 40, "e" * 40, 1000),
        sink=lambda url, headers, body: 202,  # another receiver answered; the hub never saw it
        now=scene.now(),
    )
    assert answered is not None
    scene.run()
    assert scene.gaps() == []  # younger than `SETTLE_SECONDS`
    scene.later(ledger.SETTLE_SECONDS + 1)
    assert scene.gaps() == [(answered.delivery.delivery_id, "unstored", 202, None)]
    assert scene.reasons() == ["unstored"]
    assert scene.health()["open_unstored"] == 1
    body = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()
    assert body["hooks"][0]["open"] == {"failed": 0, "signature": 0, "unstored": 1}
    assert scene.arrive(answered) == 200  # a person's redelivery
    scene.later()
    assert scene.gaps() == [(answered.delivery.delivery_id, "unstored", 202, "stored")]
    assert scene.health()["open_unstored"] == 0
    scene.watch.hub.clock.advance(1)
    gone = scene.hooks.send(
        APP_ID,
        "push",
        gh.push(repo(), "refs/heads/main", "0" * 40, "f" * 40, 1000),
        sink=lambda url, headers, body: 202,
        now=scene.now(),
    )
    assert gone is not None
    scene.later(ledger.SETTLE_SECONDS + 1)
    scene.later(ledger.WINDOW_SECONDS)
    assert (gone.delivery.delivery_id, "unstored", 202, "expired") in scene.gaps()


def test_a_wrong_secret_backlog_is_imported_when_its_walk_spans_several_passes(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 6 of the third pass: the accepted delivery the walk saw on its first page is kept across its passes, so
    the backlog import follows also when the walk ends in a later pass."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    monkeypatch.setattr(listing, "PER_PAGE", 2)
    for index in range(4):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    scene.run()
    assert scene.health()["open_signature"] == 4
    monkeypatch.setattr(ledger, "WALK_PAGES", 1)
    scene.watch.hub.clock.advance(1)
    scene.push(after="d" * 40)
    scene.push(after="e" * 40)  # the walk's first page: two accepted deliveries; its later pages hold none
    scene.later()
    assert scene.health()["walk_cursor"] is not None
    assert scene.health()["walk_accepted_at"] is not None
    for _ in range(3):
        scene.later()
        if scene.health()["walk_cursor"] is None:
            break
    assert scene.health()["walk_cursor"] is None
    assert scene.health()["import_reason"] == "missing"
    assert scene.health()["open_signature"] == 0


def test_a_list_request_that_fails_mid_pass_keeps_the_pages_already_compared(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 7 of the third pass: the walk is saved with the cursor and counts reached before the failure, so the
    next pass goes on from there and the walk's count of missing deliveries is complete."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 5)
    scene.push()
    scene.run()
    scene.down = True
    for index in range(1, 251):
        scene.push(after=f"{index:040x}")
    scene.down = False

    def fail_next() -> None:
        scene.source.on_page = None
        scene.source.failure = "unreachable"  # the second request of the pass fails

    scene.source.on_page = fail_next
    scene.later()
    health = scene.health()
    assert health["error"] == "unreachable"
    assert health["walk_cursor"] is not None
    assert health["walk_missing"] == listing.PER_PAGE
    assert "list_failed" in scene.reasons()  # the save and the failure share one time (delta review item 3)
    pages = scene.source.pages
    scene.source.failure = None
    scene.later()
    assert scene.source.pages - pages == 2  # from the kept cursor: the two pages left
    assert scene.health()["walk_cursor"] is None
    assert scene.health()["open_failed"] == 250


def test_a_budget_that_drops_below_the_floor_mid_walk_keeps_the_walk(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delta review item 1: the pages compared before the budget dropped below `BUDGET_FLOOR` stay with the walk
    (cursor, count, accepted delivery), the hook shows `throttled`, and the next pass goes on."""
    monkeypatch.setattr(ledger, "WALK_PAGES", 5)
    scene.push()
    scene.run()
    scene.down = True
    for index in range(1, 251):
        scene.push(after=f"{index:040x}")
    scene.down = False
    scene.watch.hub.clock.advance(1)
    scene.push(after="c" * 40)  # accepted, on the walk's first page
    calls = [0]

    def budget(now: float) -> int:
        del now
        calls[0] += 1
        return ledger.BUDGET_FLOOR - 1 if calls[0] == 2 else READING  # low after the first page

    scene.source.budget = budget  # type: ignore[method-assign]
    pages = scene.source.pages
    scene.later()
    health = scene.health()
    assert scene.source.pages - pages == 1
    assert health["error"] == "throttled"
    assert health["walk_cursor"] is not None
    assert health["walk_missing"] == listing.PER_PAGE - 1
    assert health["walk_accepted_at"] is not None
    assert "list_failed" in scene.reasons()
    scene.later()
    health = scene.health()
    assert (health["walk_cursor"], health["error"], health["open_failed"]) == (None, None, 250)


def _past_deadline_on_the_next_page(scene: Scene) -> None:
    """The next list answer arrives after the pass's deadline: the walk ends, its import stops after one batch."""
    start = scene.source.pages
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(
        ledger.DEADLINE_SECONDS + 1 if scene.source.pages == start + 1 else 0
    )


def test_a_wrong_secret_import_cut_in_its_failed_part_is_finished_by_the_next_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delta review item 1: the deadline cuts the import's `failed` part, so its `signature` part waits as well; the
    next pass closes both kinds before anything else (its own list request fails here, so only the resume closes)."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(4):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    for index in range(store.BATCH + 10):
        scene.push(drop=True, after=f"{100 + index:040x}")
    scene.push(after="c" * 40)  # accepted: the secret works again
    _past_deadline_on_the_next_page(scene)
    scene.later()
    health = scene.health()
    assert health["import_reason"] == "missing"
    assert (health["import_since"] is not None, health["import_before"] is not None) == (True, True)
    assert (health["open_failed"], health["open_signature"]) == (10, 4)
    scene.source.on_page = None
    scene.source.failure = "unreachable"
    scene.later()
    health = scene.health()
    assert (health["open_failed"], health["open_signature"]) == (0, 0)
    assert (health["import_since"], health["import_before"]) == (None, None)


def test_a_pass_with_only_the_signature_part_of_an_import_pending_closes_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delta review item 1: the `failed` part finished, the deadline cut the `signature` part; the next pass resumes
    with `import_before` alone."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    monkeypatch.setattr(ledger, "WALK_PAGES", 30)
    for index in range(store.BATCH + 10):
        scene.push(secret=b"\x01" * 32, after=f"{index:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    for index in range(4):
        scene.push(drop=True, after=f"{100 + index:040x}")
    scene.push(after="c" * 40)
    _past_deadline_on_the_next_page(scene)
    scene.later()
    health = scene.health()
    assert (health["import_since"], health["import_before"] is not None) == (None, True)
    assert (health["open_failed"], health["open_signature"]) == (0, 10)
    scene.source.on_page = None
    scene.source.failure = "unreachable"
    scene.later()
    health = scene.health()
    assert (health["open_signature"], health["import_before"]) == (0, None)


def test_unstored_gaps_count_as_missing_and_an_import_closes_them(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delta review item 4: `unstored` gaps count toward `MAX_MISSING` like `failed` ones and close at the import."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(1)
    for index in range(4):
        sent = scene.hooks.send(
            APP_ID,
            "push",
            gh.push(repo(), "refs/heads/main", "0" * 40, f"{200 + index:040x}", 1000),
            sink=lambda url, headers, body: 202,
            now=scene.now(),
        )
        assert sent is not None
    scene.later(ledger.SETTLE_SECONDS + 1)
    health = scene.health()
    assert health["import_reason"] == "missing"
    assert health["open_unstored"] == 0
    assert {(row[1], row[3]) for row in scene.gaps()} == {("unstored", "import")}


def test_nothing_below_the_first_walk_s_floor_is_compared_or_counted_later(scene: Scene) -> None:
    """Delta review item 5: a failed delivery 1 100 s before the hook's first pass lies below its first floor; the
    sweeps after it neither open a gap for it nor count it beyond the margin."""
    old = scene.push(drop=True)
    scene.watch.hub.clock.advance(1100)
    scene.push(after="b" * 40)
    scene.run()
    assert scene.health()["first_floor"] is not None
    _passes_with_traffic(scene, ledger.SWEEP_SECONDS + 2 * ledger.PASS_SECONDS, 1000)
    assert old.delivery.delivery_id not in {row[0] for row in scene.gaps()}
    assert ledger.STATS.beyond == {}


def test_a_reading_later_in_the_pass_clears_budget_unknown(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 8 of the third pass: the hook records whether the pass's last reading was missing; the first request
    had none, its answer brought one, so the hook's row does not record `budget_unknown`."""
    monkeypatch.setattr(listing, "PER_PAGE", 1)
    scene.push()
    scene.push(after="b" * 40)
    answers = iter([None, READING, READING, READING])
    scene.source.budget = lambda now: next(answers)  # type: ignore[method-assign]
    scene.run()
    assert scene.health()["budget_unknown"] is False


def test_a_failing_hook_does_not_stop_the_next_hook_s_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 9 of the third pass: the passes run one after another and a failure of one is logged, not raised."""

    @dataclass
    class Broken:
        kind: str = "app"
        hook: str = "app:1"
        identity: str = "app:1"

        def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
            raise RuntimeError("a defect of one source")

        def budget(self, now: float) -> int | None:
            return READING

    scene.push(drop=True)
    monkeypatch.setattr(sources, "of", lambda config: [Broken(), scene.source])
    hub = scene.watch.hub.app.state.hub
    on = SimpleNamespace(
        config=SimpleNamespace(features=Switches("prd", frozenset({GITHUB_DELIVERY_LEDGER}))),
        pool=hub.pool,
        clock=hub.clock,
    )
    ledger.run_job(on)
    assert scene.source.pages == 1
    assert scene.health()["open_failed"] == 1
    lease = scene.watch.desk.rows("SELECT lease_until FROM hub.gh_hook_health WHERE hook = 'app:1'")
    assert lease == [(None,)]  # the broken pass released its lease


def test_an_import_shows_for_import_seconds_and_then_clears(scene: Scene) -> None:
    """The hook is not shown healthy while an import is unconsumed; the reader's reconciliation consumes it until S3,
    and the walk after `IMPORT_SECONDS` clears the record, so no alarm stays."""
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
