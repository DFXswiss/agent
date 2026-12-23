"""U-HUB-delivery-redelivery (ADR-2032 package S1c): the ledger asks GitHub to send the missing deliveries again.

The scene of `test_delivery_ledger` (the double's App webhook posting into the hub's real webhook route, the ledger
reading its list through `DoubleSource`) with the redelivery switched on (`Scene.redeliver`): the double's
`HookLedger.redeliver` posts the delivery again as GitHub does. Each case is one test: the plan's "never comes" closed
within 90 seconds of the listing, the bounds per pass, per hour and per gap, a refusal never asked again in the next
pass, a delivery GitHub can no longer send, the answers that are the hook's (a rate limit, no answer), a request the
source did not send, the App's budget, a wrong secret asked only after the secret works again, a gap of S1a's version,
an import as the other path, a failure of the step that never stops the comparison, the lease, the deadline, the record
of every ask, the route, the textfile and the job's switch.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.deliveryledger import ledger, listing, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER, GITHUB_DELIVERY_REDELIVERY, Switches
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_delivery_ledger import HOOK, Scene
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import create, secret_of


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
    found = Scene(watch, secret_of(create(admin(watch), "DFX-Org")))
    found.redeliver = True
    return found


def asks(scene: Scene) -> list[tuple[Any, ...]]:
    """`(delivery_id, attempt_id, http_status, outcome)` of every recorded redelivery, in their order."""
    return [
        tuple(row)
        for row in scene.watch.desk.rows(
            "SELECT delivery_id, attempt_id, http_status, outcome FROM hub.gh_redelivery ORDER BY id"
        )
    ]


def gap_state(scene: Scene, delivery_id: str) -> tuple[Any, ...]:
    """`(asks, ask_at, closed_by)` of the gap of `delivery_id`."""
    rows = scene.watch.desk.rows(
        "SELECT asks, ask_at, closed_by FROM hub.gh_delivery_gap WHERE delivery_id = %s", delivery_id
    )
    return tuple(rows[0])


def lost_ones(scene: Scene, count: int, start: int = 1) -> list[Any]:
    """`count` deliveries GitHub tried and failed (each a push with its own commit)."""
    return [scene.push(drop=True, after=f"{index:040x}") for index in range(start, start + count)]


def test_a_delivery_that_never_comes_is_redelivered_and_closed_within_90_seconds(scene: Scene) -> None:
    """Plan 5.2 "never comes": the double drops a delivery, the list names it, the hub asks for it in the same pass,
    GitHub sends it again, and the next pass closes the gap `stored` - 30 seconds after the listing, within the 90."""
    lost = scene.push(drop=True)
    listed_at = scene.watch.hub.clock()
    scene.run()
    assert scene.source.redeliveries == [lost.id]
    assert scene.stored() == 1  # GitHub sent it again; the hub's route stored it
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 202, "asked")]
    assert gap_state(scene, lost.delivery.delivery_id)[:1] == (1,)
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert scene.reasons() == []
    assert scene.watch.hub.clock() - listed_at <= timedelta(seconds=90)
    assert ledger.STATS.asked == {(HOOK, "asked"): 1}
    assert ledger.STATS.arrived[HOOK][1] == 1
    assert 0 <= ledger.STATS.arrived[HOOK][0] <= 90
    assert scene.source.redeliveries == [lost.id]  # a closed gap is never asked again
    assert scene.hooks.hook(6080269) is not None
    attempts = scene.hooks.hook(6080269).attempts  # type: ignore[union-attr]
    assert [a.redelivery for a in attempts] == [False, True]  # the redelivery is its own attempt of the same delivery


def test_the_redelivery_is_listed_as_a_new_attempt_and_settles_nothing_twice(scene: Scene) -> None:
    """The echo of a redelivery is the delivery itself: GitHub lists it as a new attempt with the same delivery ID and
    the answer `2XX`, which the next walk holds; no second gap opens."""
    scene.push(drop=True)
    scene.run()
    scene.later()
    scene.later(ledger.SWEEP_SECONDS)
    assert len(scene.gaps()) == 1
    assert len(asks(scene)) == 1


def test_an_unstored_delivery_is_redelivered_too(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub lists an answer `2XX` for a delivery the hub does not hold (another receiver answered): the gap is due
    at once like a failed one, and the redelivery to this hub's route stores it."""
    monkeypatch.setattr(scene, "sink", lambda url, headers, body: 200)
    lost = scene.push()
    monkeypatch.undo()
    scene.watch.hub.clock.advance(ledger.SETTLE_SECONDS + 1)
    scene.run()
    assert scene.source.redeliveries == [lost.id]
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "unstored", 200, "stored")]


def test_a_pass_asks_at_most_its_bound_the_rest_in_the_next_passes(scene: Scene) -> None:
    """The bound of a burst (ledger docstring): `REDELIVER_PER_PASS` a pass, in the order the gaps became due."""
    lost = lost_ones(scene, ledger.REDELIVER_PER_PASS + 3)
    scene.run()
    assert len(scene.source.redeliveries) == ledger.REDELIVER_PER_PASS
    scene.later()
    assert sorted(scene.source.redeliveries) == sorted(a.id for a in lost)
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert scene.reasons() == []


def test_the_hour_bounds_the_asks_of_a_hook(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """`MAX_ASKS_PER_HOUR` per hook and hour of the hub's clock, kept on the hook's row across passes; the next hour
    starts anew."""
    monkeypatch.setattr(ledger, "MAX_ASKS_PER_HOUR", 5)
    start = scene.watch.hub.clock()
    scene.watch.hub.clock.advance(3600 - start.minute * 60 - start.second - start.microsecond / 1e6 - 70)
    lost_ones(scene, 9)
    scene.run()
    scene.later()
    scene.later()  # still the same hour: the bound holds
    assert len(scene.source.redeliveries) == 5
    rows = scene.watch.desk.rows("SELECT ask_hour, ask_count FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert rows[0][1] == 5
    scene.later()  # the next hour
    assert len(scene.source.redeliveries) == 9
    rows = scene.watch.desk.rows("SELECT ask_hour, ask_count FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert rows[0][1] == 4  # the count of the new hour starts anew


def test_a_refused_redelivery_is_asked_again_only_after_its_wait_and_at_most_max_asks_times(scene: Scene) -> None:
    """A refusal is never asked again in the next pass: it waits `REASK_SECONDS * 2 ** asks`, and after `MAX_ASKS`
    it is never due again and stays open."""
    scene.hooks.refuse = 500
    lost = scene.push(drop=True)
    scene.run()
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 500, "refused")]
    for _ in range(3):
        scene.later()
    assert len(asks(scene)) == 1  # 90 seconds later: still waiting for its 120
    scene.later(ledger.REASK_SECONDS)
    assert len(asks(scene)) == 2
    scene.later(2 * ledger.REASK_SECONDS)
    scene.later(4 * ledger.REASK_SECONDS)
    assert len(asks(scene)) == ledger.MAX_ASKS
    assert gap_state(scene, lost.delivery.delivery_id) == (ledger.MAX_ASKS, None, None)
    scene.later(3600)
    assert len(asks(scene)) == ledger.MAX_ASKS
    assert scene.reasons() == ["missing"]
    assert ledger.STATS.asked == {(HOOK, "refused"): ledger.MAX_ASKS}


def test_an_accepted_ask_whose_delivery_does_not_come_is_asked_again(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.down = True  # GitHub takes the ask, but the hub does not answer its post
    scene.run()
    assert asks(scene)[0][3] == "asked"
    scene.later(ledger.REASK_SECONDS)
    assert len(asks(scene)) == 2
    scene.down = False
    scene.later(2 * ledger.REASK_SECONDS)
    scene.later()
    assert scene.gaps()[0][3] == "stored"
    assert gap_state(scene, lost.delivery.delivery_id)[0] == 3


def test_a_delivery_github_cannot_send_again_closes_expired(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.hooks.refuse = 404
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "expired")]
    assert scene.health()["open_failed"] == 0
    assert scene.reasons() == []
    assert ledger.STATS.closed[(HOOK, "expired")] == 1
    assert asks(scene)[0][3] == "gone"


@pytest.mark.parametrize(("refused", "outcome"), [(429, "rate_limited"), (401, "unauthorized")])
def test_an_answer_of_the_hook_ends_the_pass_s_asks_and_leaves_the_gap_due(
    scene: Scene, refused: int, outcome: str
) -> None:
    lost = {attempt.id: attempt for attempt in lost_ones(scene, 3)}
    scene.hooks.refuse = refused
    scene.run()
    assert len(scene.source.redeliveries) == 1
    [(delivery_id, attempt_id, status, found)] = asks(scene)
    assert (delivery_id, status, found) == (lost[attempt_id].delivery.delivery_id, refused, outcome)
    assert gap_state(scene, delivery_id)[0] == 0  # the gap's own count does not move
    scene.hooks.refuse = None
    scene.later()
    assert len(scene.source.redeliveries) == 4  # the same gap again, then the other two


def test_a_redelivery_without_an_answer_is_recorded_and_ends_the_pass_s_asks(scene: Scene) -> None:
    lost_ones(scene, 2)
    scene.source.redelivery_failure = "timeout"
    scene.run()
    assert [row[2:] for row in asks(scene)] == [(0, "no_answer")]
    assert ledger.STATS.asked == {(HOOK, "no_answer"): 1}


def test_a_redelivery_the_source_did_not_send_records_nothing(scene: Scene) -> None:
    lost_ones(scene, 2)
    scene.source.redelivery_failure = "throttled"
    scene.run()
    assert asks(scene) == []
    assert len(scene.source.redeliveries) == 1
    assert ledger.STATS.asked == {(HOOK, "not_sent"): 1}


def test_no_redelivery_below_the_budget_floor_and_one_a_pass_without_a_reading(scene: Scene) -> None:
    lost_ones(scene, 3)
    scene.source.left = ledger.BUDGET_FLOOR + 1
    pages = scene.source.pages

    def drop() -> None:  # the budget falls below the floor after the list
        scene.source.left = ledger.BUDGET_FLOOR - 1

    scene.source.on_page = drop
    scene.run()
    assert scene.source.pages == pages + 1
    assert scene.source.redeliveries == []
    scene.source.on_page = None
    scene.source.left = None
    scene.later()
    assert len(scene.source.redeliveries) == 1  # without a reading: one ask a pass


def test_a_wrong_secret_is_asked_only_once_a_later_delivery_was_accepted(scene: Scene) -> None:
    """GitHub signs a redelivery with the hook's current secret: a `signature` gap is due only once the hook's list
    shows a later delivery accepted, then it is asked and arrives."""
    refused = scene.push(secret=b"\x01" * 32)
    assert refused.status_code == 401
    scene.run()
    assert scene.source.redeliveries == []
    assert gap_state(scene, refused.delivery.delivery_id) == (0, None, None)
    scene.watch.hub.clock.advance(1)
    scene.push()  # the secret works again
    scene.later()
    assert scene.source.redeliveries == [refused.id]
    scene.later()
    assert [row[3] for row in scene.gaps()] == ["stored"]
    assert scene.reasons() == []


def test_a_signature_gap_whose_asks_are_spent_is_never_made_due_again(scene: Scene) -> None:
    refused = scene.push(secret=b"\x01" * 32)
    scene.run()
    scene.hooks.refuse = 500
    for index in range(ledger.MAX_ASKS):
        scene.watch.hub.clock.advance(ledger.REASK_SECONDS * 2**index)
        scene.push(after=f"{index + 1:040x}")  # each walk sees a later delivery accepted
        scene.later()
    assert gap_state(scene, refused.delivery.delivery_id)[:2] == (ledger.MAX_ASKS, None)
    scene.watch.hub.clock.advance(3600)
    scene.push(after=f"{99:040x}")
    scene.later()
    assert len(asks(scene)) == ledger.MAX_ASKS


def test_signature_gaps_are_made_due_in_batches(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "BATCH", 2)
    monkeypatch.setattr(ledger, "REDELIVER_PER_PASS", 10)
    for index in range(5):
        scene.push(secret=b"\x01" * 32, after=f"{index + 1:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert len(scene.source.redeliveries) == 5


def test_the_deadline_ends_the_making_due_of_signature_gaps(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "BATCH", 1)
    for index in range(3):
        scene.push(secret=b"\x01" * 32, after=f"{index + 1:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    armed: list[int] = []
    arm = store.arm_signature

    def slow(*args: Any) -> int:
        armed.append(arm(*args))
        scene.watch.hub.clock.advance(ledger.DEADLINE_SECONDS)  # the pass's deadline passes during the first
        return armed[-1]

    monkeypatch.setattr(store, "arm_signature", slow)
    scene.later()
    assert armed == [1]
    assert scene.source.redeliveries == []  # past the deadline nothing is asked either


def test_a_gap_of_s1a_s_version_is_never_asked(scene: Scene) -> None:
    """A gap opened before the migration of S1c has no attempt, so it is never due."""
    now = scene.watch.hub.clock()
    scene.watch.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, http_status, reason, delivered_at, listed_at)"
        " VALUES (%s, 'old-1', 0, 'failed', %s, %s)",
        HOOK,
        now,
        now,
    )
    scene.run()
    assert scene.source.redeliveries == []
    assert gap_state(scene, "old-1") == (0, None, None)


def test_the_switch_off_asks_nothing(scene: Scene) -> None:
    scene.redeliver = False
    lost = scene.push(drop=True)
    scene.run()
    scene.later()
    assert scene.source.redeliveries == []
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert scene.arrive(lost) == 200  # a person's redelivery from GitHub's list
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert ledger.STATS.arrived == {}  # the measurement counts only the hub's own redeliveries


def test_an_import_is_the_other_path_and_its_gaps_are_never_asked(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ledger, "MAX_MISSING", 3)
    lost_ones(scene, 4)
    scene.run()
    assert {row[3] for row in scene.gaps()} == {"import"}
    assert scene.source.redeliveries == []


def test_a_failed_list_request_asks_nothing(scene: Scene) -> None:
    scene.redeliver = False
    lost_ones(scene, 1)
    scene.run()
    scene.redeliver = True
    scene.source.failure = "unauthorized"
    scene.later()
    assert scene.source.redeliveries == []


def test_a_failure_of_the_redelivery_never_stops_the_comparison(scene: Scene) -> None:
    lost_ones(scene, 1)

    def broken(attempt_id: int) -> int:
        raise RuntimeError("broken")

    scene.source.redeliver = broken  # type: ignore[method-assign]
    assert scene.run()
    assert scene.health()["compared_at"] == scene.watch.hub.clock()
    assert scene.health()["lease_until"] is None
    assert ledger.STATS.asked == {(HOOK, "error"): 1}
    assert scene.reasons() == ["missing"]


def test_a_lost_lease_during_the_asks_ends_the_pass(scene: Scene) -> None:
    lost_ones(scene, 2)
    original = scene.source.redeliver

    def steal(attempt_id: int) -> int:
        with scene.watch.hub.app.state.hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.gh_hook_health SET lease_holder = gen_random_uuid() WHERE hook = %s", (HOOK,)
            )
        return original(attempt_id)

    scene.source.redeliver = steal  # type: ignore[method-assign]
    assert scene.run()
    assert asks(scene) == []  # the ask's record needs the lease
    assert ledger.STATS.asked == {}


def test_the_deadline_ends_the_asks(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    lost_ones(scene, 3)
    original = scene.source.redeliver

    def slow(attempt_id: int) -> int:
        scene.watch.hub.clock.advance(ledger.DEADLINE_SECONDS)
        return original(attempt_id)

    scene.source.redeliver = slow  # type: ignore[method-assign]
    scene.run()
    assert len(scene.source.redeliveries) == 1


def test_the_route_shows_the_asks_of_the_hour_and_of_each_gap(scene: Scene) -> None:
    scene.hooks.refuse = 500
    lost = scene.push(drop=True)
    scene.run()
    body = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()
    [hook] = body["hooks"]
    assert hook["redelivery"]["asks"] == 1
    [gap] = body["gaps"]
    assert gap["delivery_id"] == lost.delivery.delivery_id
    assert gap["asks"] == 1
    assert "ask_at" in gap
    scene.later(ledger.REASK_SECONDS)
    scene.later(2 * ledger.REASK_SECONDS)
    scene.later(4 * ledger.REASK_SECONDS)
    [gap] = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()["gaps"]
    assert gap["asks"] == ledger.MAX_ASKS
    assert "ask_at" not in gap


def test_the_textfile_shows_the_redeliveries_from_zero(scene: Scene) -> None:
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    for outcome in ledger.ASK_OUTCOMES:
        assert f'agent_hub_github_redeliveries_total{{hook="{HOOK}",outcome="{outcome}"}} 0' in lines
    for suffix in ("sum", "count", "max"):
        assert f'agent_hub_github_redelivery_seconds_{suffix}{{hook="{HOOK}"}} 0' in lines
    scene.push(drop=True)
    scene.run()
    scene.later()
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    assert f'agent_hub_github_redeliveries_total{{hook="{HOOK}",outcome="asked"}} 1' in lines
    assert f'agent_hub_github_redelivery_seconds_count{{hook="{HOOK}"}} 1' in lines
    assert "# TYPE agent_hub_github_redelivery_seconds_max gauge" in lines


def test_the_measurement_keeps_the_longest_and_the_sum(stats: ledger.Stats) -> None:
    stats.redelivered(HOOK, [])
    assert stats.arrived == {}
    stats.redelivered(HOOK, [30.0, 10.0])
    stats.redelivered(HOOK, [5.0])
    assert stats.arrived[HOOK] == (45.0, 3, 30.0)


def test_the_job_redelivers_only_while_its_switch_is_on(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    lost_ones(scene, 1)
    monkeypatch.setattr(sources, "of", lambda config: [scene.source])
    hub = scene.watch.hub.app.state.hub

    def context(*names: str) -> SimpleNamespace:
        return SimpleNamespace(
            config=SimpleNamespace(features=Switches("prd", frozenset(names))), pool=hub.pool, clock=hub.clock
        )

    ledger.run_job(context(GITHUB_DELIVERY_LEDGER))
    assert scene.source.redeliveries == []
    scene.watch.hub.clock.advance(ledger.PASS_SECONDS)
    ledger.run_job(context(GITHUB_DELIVERY_REDELIVERY))  # the ledger off: nothing
    assert scene.source.redeliveries == []
    ledger.run_job(context(GITHUB_DELIVERY_LEDGER, GITHUB_DELIVERY_REDELIVERY))
    assert len(scene.source.redeliveries) == 1


@pytest.mark.parametrize(("asked", "expected"), [(0, 120), (1, 240), (2, 480), (3, None)])
def test_the_wait_doubles_and_ends_after_max_asks(asked: int, expected: int | None) -> None:
    now = ledger._hour(scene_time())
    found = ledger.next_ask(asked, now)
    assert found == (None if expected is None else now + timedelta(seconds=expected))


def scene_time() -> datetime:
    return datetime(2026, 12, 23, 10, 17, 5, 123, tzinfo=UTC)


def _claimed(ask_hour: datetime, ask_count: int) -> store.Claimed:
    return store.Claimed(
        compared_through=None,
        compared_at=None,
        swept_through=None,
        walk_cursor=None,
        walk_top_at=None,
        walk_started_at=None,
        walk_missing=0,
        walk_floor=None,
        walk_sweep=False,
        walk_accepted_at=None,
        stored_seq=None,
        open_signature=0,
        import_since=None,
        import_until=None,
        import_before=None,
        first_floor=None,
        ask_hour=ask_hour,
        ask_count=ask_count,
    )


def test_the_room_of_a_pass() -> None:
    now = scene_time()
    hour = ledger._hour(now)
    assert (hour.minute, hour.second, hour.microsecond) == (0, 0, 0)
    claimed = _claimed(hour, ledger.MAX_ASKS_PER_HOUR - 2)
    assert ledger._room(claimed, 0, now) == 2
    assert ledger._room(claimed, 2, now) == 0
    older = _claimed(hour - timedelta(hours=1), ledger.MAX_ASKS_PER_HOUR)
    assert ledger._room(older, 0, now) == ledger.REDELIVER_PER_PASS
    assert ledger._room(older, 3, now) == 1


def test_the_outcome_of_github_s_answer() -> None:
    assert [listing.asked(status) for status in (200, 201, 202, 203, 404, 422, 403, 429, 401, 500, 0)] == [
        "asked",
        "asked",
        "asked",
        "refused",
        "gone",
        "gone",
        "rate_limited",
        "rate_limited",
        "unauthorized",
        "refused",
        "refused",
    ]
    assert listing.attempts_path(12) == "/app/hook/deliveries/12/attempts"
