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
from types import SimpleNamespace
from typing import Any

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
    kind: str = "app"
    hook: str = HOOK

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        if self.failure is not None:
            raise listing.Failed(self.failure)
        self.pages += 1
        items, following = self.hooks.page(APP_ID, cursor, listing.PER_PAGE, self.now())
        link = None
        if following is not None:
            link = f'<https://api.github.invalid/app/hook/deliveries?per_page=100&cursor={following}>; rel="next"'
        return 200, json.dumps(items).encode(), link

    def redeliver(self, attempt_id: int) -> int:
        return self.hooks.redeliver(APP_ID, attempt_id, sink=self.sink, now=self.now())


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
            "SELECT through_at, compared_at, walk_cursor, walk_missing, accepted_at, error, import_reason,"
            " open_failed, open_signature, lease_until FROM hub.gh_hook_health WHERE hook = %s",
            HOOK,
        )
        names = (
            "through_at",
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
        """`(delivery_id, reason, status_code, asks, closed_by)` of every gap, oldest first."""
        return [
            tuple(row)
            for row in self.watch.desk.rows(
                "SELECT delivery_id, reason, status_code, asks, closed_by FROM hub.gh_delivery_gap"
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
    assert health["through_at"] is not None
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
    for _ in range(40):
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


def test_a_hook_another_process_holds_is_skipped(scene: Scene) -> None:
    scene.push()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        assert store.claim(connection, HOOK, "app", scene.watch.hub.clock()) is not None
    assert not scene.run()
    assert scene.source.pages == 0
    scene.watch.hub.clock.advance(store.LEASE_SECONDS)
    assert scene.run()


def test_a_redelivery_github_cannot_send_any_more_closes_the_gap(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.source.redeliver = lambda attempt_id: 422  # type: ignore[method-assign]
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 0, "expired")]
    assert ledger.STATS.asked == {(HOOK, "gone"): 1}


def test_a_redelivery_that_fails_to_send_is_counted_and_asked_again(scene: Scene) -> None:
    lost = scene.push(drop=True)

    def failing(attempt_id: int) -> int:
        raise listing.Failed("unreachable")

    scene.source.redeliver = failing  # type: ignore[method-assign]
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, 1, None)]
    assert ledger.STATS.asked == {(HOOK, "unreachable"): 1}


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
    assert gap["asks"] == 1
    scene.push()
    scene.source.failure = "hook_missing"
    scene.later(ledger.COMPARED_SECONDS + 1)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.gh_hook_health SET import_reason = 'window', import_at = now() WHERE hook = %s", (HOOK,)
        )
    body = operator.browser.get("/v1/platform/github-mirror").json()
    assert body["hooks"][0]["error"]["code"] == "hook_missing"
    assert body["hooks"][0]["import"]["reason"] == "window"
    assert body["hooks"][0]["reasons"] == ["not_compared", "list_failed", "missing"]
    assert "newest_delivery_at" in body


def test_a_hook_whose_list_never_answered_shows_no_comparison(scene: Scene) -> None:
    scene.source.failure = "unauthorized"
    scene.run()
    [hook] = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()["hooks"]
    assert hook["reasons"] == ["not_compared", "list_failed"]
    assert hook["error"]["code"] == "unauthorized"
    assert not {"through_at", "compared_at", "listed_at"} & set(hook)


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
        lines = ledger.lines(connection, scene.watch.hub.clock())
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="missing"}} 1' in lines
    assert f'agent_hub_github_hook_unhealthy{{hook="{HOOK}",reason="signature"}} 0' in lines
    assert f'agent_hub_github_hook_compared_age_seconds{{hook="{HOOK}"}} 0' in lines
    assert f'agent_hub_github_hook_open_gaps{{hook="{HOOK}",reason="failed"}} 1' in lines
    assert f'agent_hub_github_delivery_gaps_total{{hook="{HOOK}",reason="failed"}} 1' in lines
    assert f'agent_hub_github_redeliveries_total{{hook="{HOOK}",outcome="asked"}} 1' in lines
    assert f'agent_hub_github_delivery_lists_total{{hook="{HOOK}",outcome="ok"}} 1' in lines
    scene.later()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock())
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
