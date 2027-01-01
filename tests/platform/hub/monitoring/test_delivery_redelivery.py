"""U-HUB-delivery-redelivery (ADR-2032 package S1c): the ledger asks GitHub to send the missing deliveries again.

The scene of `test_delivery_ledger` (the double's App webhook posting into the hub's real webhook route, the ledger
reading its list through `DoubleSource`) with the redelivery switched on (`Scene.redeliver`): the double's
`HookLedger.redeliver` posts the delivery again as GitHub does. Each case is one test (`agent_hub.deliveryledger.
redelivery`, steps 1 to 6): the plan's "never comes" closed within 90 seconds of the listing; the ask counted before
its request and an answer never recorded made visible; the bounds per pass and per estimated rolling hour of an
identity, and that estimate's worst case in a real 60 minutes; a gap's asks spread over GitHub's three days; the
answers that are the hook's (a rate limit, a refusal, GitHub's own failure) holding the hook instead of spending the
gap's asks; a request without an answer; a request the source did not send; the webhook's address; the App's budget; a
wrong secret asked only after the secret works again, and again after a second wrong secret; a gap of S1a's version; an
unfinished walk and a pending import, which ask nothing; a failure of the step that never stops the comparison; the
lease; the deadline; the route, the textfile and the job's switch. The statements' own conditions are pinned against
the database at the end (`askstore`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.deliveryledger import askstore, contents, ledger, listing, redelivery, sources, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER, GITHUB_DELIVERY_REDELIVERY, Switches
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_delivery_ledger import ADDRESS, APP_ID, HOOK, Scene
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import create, secret_of

WRONG = b"\x01" * 32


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
    """`(asks, ask_at, closed_by, ask_pending)` of the gap of `delivery_id`."""
    rows = scene.watch.desk.rows(
        "SELECT asks, ask_at, closed_by, ask_pending FROM hub.gh_delivery_gap WHERE delivery_id = %s", delivery_id
    )
    return tuple(rows[0])


def hold_of(scene: Scene) -> tuple[Any, ...]:
    """`(ask_hold_until, ask_holds, address_state)` of the scene's hook."""
    rows = scene.watch.desk.rows(
        "SELECT ask_hold_until, ask_holds, address_state FROM hub.gh_hook_health WHERE hook = %s", HOOK
    )
    return tuple(rows[0])


def lost_ones(scene: Scene, count: int, start: int = 1) -> list[Any]:
    """`count` deliveries GitHub tried and failed (each a push with its own commit)."""
    return [scene.push(drop=True, after=f"{index:040x}") for index in range(start, start + count)]


def at_hour(scene: Scene, seconds: float) -> datetime:
    """Move the hub's clock to `seconds` after the start of its next hour; that start."""
    now = scene.watch.hub.clock()
    start = redelivery.hour_of(now) + timedelta(hours=1)
    scene.watch.hub.clock.advance((start - now).total_seconds() + seconds)
    return start


def mirror(scene: Scene) -> dict[str, Any]:
    found: dict[str, Any] = admin(scene.watch).browser.get("/v1/platform/github-mirror").json()
    return found


# --- the plan's case and the echo ---


def test_a_delivery_that_never_comes_is_redelivered_and_closed_within_90_seconds(scene: Scene) -> None:
    """Plan 5.2 "never comes": the double drops a delivery, the list names it, the hub asks for it in the same pass,
    GitHub sends it again, and the next pass closes the gap `stored` - 30 seconds after the listing, within the 90."""
    lost = scene.push(drop=True)
    listed_at = scene.watch.hub.clock()
    scene.run()
    assert scene.source.redeliveries == [lost.id]
    assert scene.stored() == 1  # GitHub sent it again; the hub's route stored it
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 202, "asked")]
    assert gap_state(scene, lost.delivery.delivery_id)[0] == 1
    assert gap_state(scene, lost.delivery.delivery_id)[3] is False
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert scene.reasons() == []
    assert scene.watch.hub.clock() - listed_at <= timedelta(seconds=90)
    assert ledger.STATS.asked == {(HOOK, "asked"): 1}
    assert ledger.STATS.arrived[HOOK][1] == 1
    assert 0 <= ledger.STATS.arrived[HOOK][0] <= 90
    assert scene.source.redeliveries == [lost.id]  # a closed gap is never asked again
    found = scene.hooks.hook(APP_ID)
    assert found is not None
    assert [a.redelivery for a in found.attempts] == [False, True]  # the redelivery is its own attempt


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


# --- step 1: the ask counted before its request ---


def test_the_ask_is_counted_before_its_request_leaves(scene: Scene) -> None:
    """In the request the gap already holds its ask, pending, and the identity's hour its count."""
    lost = scene.push(drop=True)
    seen: list[tuple[Any, ...]] = []
    original = scene.source.redeliver

    def look(attempt_id: int) -> listing.Answered:
        seen.append(gap_state(scene, lost.delivery.delivery_id))
        seen.append(tuple(scene.watch.desk.rows("SELECT this_hour FROM hub.gh_redelivery_budget")[0]))
        return original(attempt_id)

    scene.source.redeliver = look  # type: ignore[method-assign]
    scene.run()
    asks_then, ask_at, _closed, pending = seen[0]
    assert (asks_then, pending) == (1, True)
    assert ask_at == scene.watch.hub.clock() + timedelta(seconds=redelivery.WAITS[0])
    assert seen[1] == (1,)
    assert gap_state(scene, lost.delivery.delivery_id)[3] is False


def test_a_lost_lease_between_the_ask_and_its_answer_leaves_an_unrecorded_ask(scene: Scene) -> None:
    """The lease is lost while the request is out: the ask stays counted and pending, nothing more is written, and the
    next pass records it `unrecorded` before it asks anything; the gap is asked again only after its wait."""
    [lost, _other] = lost_ones(scene, 2)
    original = scene.source.redeliver

    def steal(attempt_id: int) -> listing.Answered:
        with scene.watch.hub.app.state.hub.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.gh_hook_health SET lease_holder = gen_random_uuid() WHERE hook = %s", (HOOK,)
            )
        return original(attempt_id)

    scene.source.redeliver = steal  # type: ignore[method-assign]
    assert scene.run()
    assert len(scene.source.redeliveries) == 1  # the lost lease ended the pass's asks
    assert asks(scene) == []  # the answer's record needs the lease
    [pending] = scene.watch.desk.rows("SELECT delivery_id, asks FROM hub.gh_delivery_gap WHERE ask_pending")
    assert pending[1] == 1
    assert ledger.STATS.asked == {}
    scene.source.redeliver = original  # type: ignore[method-assign]
    scene.later(ledger.LEASE_SECONDS)
    recorded = asks(scene)
    assert recorded[0][2:] == (0, "unrecorded")
    assert recorded[0][0] == pending[0]
    assert ledger.STATS.asked[(HOOK, "unrecorded")] == 1
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_delivery_gap WHERE ask_pending")[0][0] == 0
    del lost


# --- the bounds ---


def test_a_pass_asks_at_most_its_bound_the_rest_in_the_next_passes(scene: Scene) -> None:
    """The bound of a run of the job: `PER_PASS` a pass, in the order the gaps became due."""
    bound = redelivery.PER_PASS
    lost = lost_ones(scene, bound + 3)
    scene.run()
    assert len(scene.source.redeliveries) == bound
    scene.later()
    assert sorted(scene.source.redeliveries) == sorted(a.id for a in lost)
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert scene.reasons() == []


def test_the_pass_bound_is_shared_by_every_hook_of_an_identity(scene: Scene) -> None:
    """`Spent` counts per identity across the hooks of one run: an identity whose asks this run already spent asks
    nothing more, another identity asks."""
    lost_ones(scene, 2)
    spent = redelivery.Spent()
    for _ in range(redelivery.PER_PASS):
        spent.add(HOOK)
    pool = scene.watch.hub.app.state.hub.pool
    ledger.pass_hook(pool, scene.source, scene.watch.hub.clock, redeliver=True, address=ADDRESS, spent=spent)
    assert scene.source.redeliveries == []
    scene.watch.hub.clock.advance(ledger.PASS_SECONDS)
    spent = redelivery.Spent()
    for _ in range(redelivery.PER_PASS):
        spent.add(f"app:{APP_ID + 1}")
    ledger.pass_hook(pool, scene.source, scene.watch.hub.clock, redeliver=True, address=ADDRESS, spent=spent)
    assert len(scene.source.redeliveries) == 2
    assert spent.used(HOOK) == 2


def test_the_rolling_hour_bounds_the_asks_of_an_identity(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """`PER_HOUR` per identity in the estimated rolling hour, kept in `gh_redelivery_budget` across passes: asks early
    in an hour (10 seconds in) stay within the bound in any 60 minutes - the passes right after a clock hour's boundary
    add nothing - and the hour before counts by its share still inside the rolling hour. Asks late in an hour can
    exceed the bound in a real 60 minutes (`test_asks_late_in_an_hour_reach_the_worst_case_of_the_estimate`)."""
    monkeypatch.setattr(redelivery, "PER_HOUR", 5)
    start = at_hour(scene, 10)
    lost_ones(scene, 9)
    times: list[datetime] = []
    original = scene.source.redeliver

    def timed(attempt_id: int) -> listing.Answered:
        times.append(scene.watch.hub.clock())
        return original(attempt_id)

    scene.source.redeliver = timed  # type: ignore[method-assign]
    scene.run()
    scene.later()
    scene.later()
    assert len(times) == 5  # 4, then 1; then the bound
    scene.watch.hub.clock.advance((start + timedelta(minutes=59, seconds=50) - scene.watch.hub.clock()).total_seconds())
    scene.run()
    scene.later(20)  # 10 seconds into the next clock hour: the hour before still counts nearly whole
    scene.later()
    assert len(times) == 5
    budget = scene.watch.desk.rows("SELECT hour_start, this_hour, last_hour FROM hub.gh_redelivery_budget")[0]
    assert tuple(budget) == (start, 5, 0)  # no ask of the new hour was taken
    scene.watch.hub.clock.advance((start + timedelta(minutes=90) - scene.watch.hub.clock()).total_seconds())
    scene.run()  # half of the hour before is still inside: 5 * 0.5 = 2.5, rounded up 3, leaves room for 2
    assert len(times) == 7
    budget = scene.watch.desk.rows("SELECT hour_start, this_hour, last_hour FROM hub.gh_redelivery_budget")[0]
    assert tuple(budget) == (start + timedelta(hours=1), 2, 5)
    for index, first in enumerate(times):
        inside = [t for t in times[index:] if t - first < timedelta(hours=1)]
        assert len(inside) <= 5


def test_asks_late_in_an_hour_reach_the_worst_case_of_the_estimate(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The estimate counts the hour before's asks as if they were spread evenly. `PER_HOUR` asks in the last minute of
    an hour, then a pass every 150 seconds through the next hour, which admits one more each time the hour before's
    share drops by `1 / PER_HOUR` (at 7:30, 15:00, ... 52:30): the 60 minutes from the first ask hold
    `2 * PER_HOUR - 1`, more than the bound and fewer than `2 * PER_HOUR`, while no clock hour holds more than
    `PER_HOUR`. At a run every 30 seconds the 240 asks of an hour take its last 30 minutes, so the worst case there is
    360, 1.5 times the bound (`redelivery`'s module docstring, `test_the_bounds_are_pinned`)."""
    bound = 8
    monkeypatch.setattr(redelivery, "PER_HOUR", bound)
    start = at_hour(scene, 59 * 60)  # the clock at minute 59 of the hour that begins at `start`
    lost_ones(scene, 2 * bound)
    times: list[datetime] = []
    original = scene.source.redeliver

    def timed(attempt_id: int) -> listing.Answered:
        times.append(scene.watch.hub.clock())
        return original(attempt_id)

    scene.source.redeliver = timed  # type: ignore[method-assign]
    scene.run()
    scene.later()
    assert len(times) == bound  # 4 at minute 59, 4 at 59:30: the hour before is empty
    hour = start + timedelta(hours=1)
    scene.later()  # the next clock hour's first second: the hour before counts whole
    for _ in range(23):
        scene.later(150)
    assert scene.watch.hub.clock() == hour + timedelta(minutes=57, seconds=30)
    assert [t - hour for t in times[bound:]] == [timedelta(seconds=450 * n) for n in range(1, bound)]
    budget = scene.watch.desk.rows("SELECT hour_start, this_hour, last_hour FROM hub.gh_redelivery_budget")[0]
    assert tuple(budget) == (hour, bound - 1, bound)
    windows = [[t for t in times[index:] if t - first < timedelta(hours=1)] for index, first in enumerate(times)]
    assert max(len(window) for window in windows) == 2 * bound - 1 == len(windows[0])
    assert len([t for t in times if t < hour]) == bound


def test_a_gap_is_asked_at_its_waits_over_github_s_three_days_and_at_most_max_asks_times(scene: Scene) -> None:
    """A refusal is never asked again in the next pass: the gap waits `WAITS` (2 minutes, 15 minutes, 2 hours, 12
    hours), and after `askstore.MAX_ASKS` asks it is never asked again; it is due once more for the read of its content,
    which changes nothing while the hub knows no hook of the delivery (`test_delivery_reserve`)."""
    scene.hooks.refuse = 400
    lost = scene.push(drop=True)
    first = scene.watch.hub.clock()
    scene.run()
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 400, "refused")]
    for _ in range(3):
        scene.later()
    assert len(asks(scene)) == 1  # 90 seconds later: still waiting for its 120
    at = first
    for count, wait in enumerate(redelivery.WAITS, start=2):
        at += timedelta(seconds=wait)
        scene.watch.hub.clock.advance((at - scene.watch.hub.clock()).total_seconds() - 1)
        scene.run()
        assert len(asks(scene)) == count - 1  # one second early: not yet
        at = scene.watch.hub.clock() + timedelta(seconds=1)
        scene.later(1)
        assert len(asks(scene)) == count
    assert len(asks(scene)) == askstore.MAX_ASKS
    read_at = scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_SECONDS)
    assert gap_state(scene, lost.delivery.delivery_id)[:3] == (askstore.MAX_ASKS, read_at, None)
    assert scene.watch.hub.clock() - first < timedelta(seconds=ledger.WINDOW_SECONDS)
    scene.later(86_400)
    assert len(asks(scene)) == askstore.MAX_ASKS
    assert "missing" in scene.reasons()
    assert ledger.STATS.asked == {(HOOK, "refused"): askstore.MAX_ASKS}


def test_an_accepted_ask_whose_delivery_does_not_come_is_asked_again(scene: Scene) -> None:
    lost = scene.push(drop=True)
    scene.down = True  # GitHub takes the ask, but the hub does not answer its post
    scene.run()
    assert asks(scene)[0][3] == "asked"
    scene.later(redelivery.WAITS[0])
    assert len(asks(scene)) == 2
    scene.down = False
    scene.later(redelivery.WAITS[1])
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


# --- step 6: answers without an answer, and the hook's answers ---


@pytest.mark.parametrize("code", redelivery.SENT_CODES)
def test_a_gap_without_answers_is_asked_at_most_max_asks_times_and_the_next_gap_meanwhile(
    scene: Scene, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A request that may have reached GitHub (`SENT_CODES`) is an ask of the gap with its wait (`no_answer`), not
    the hook's: the pass goes on with the next due gap, and each gap is asked `MAX_ASKS` times in all; the hub's log
    names the code (C2 of Review 2 at 7d39d265)."""
    lost_ones(scene, 2)
    scene.source.redelivery_failure = code
    with caplog.at_level(logging.WARNING, logger="agent_hub.deliveryledger"):
        scene.run()
    assert f"hook={HOOK} redelivery without answer ({code})" in caplog.text
    assert len(scene.source.redeliveries) == 2  # the next gap is asked in the same pass
    assert [row[2:] for row in asks(scene)] == [(0, "no_answer"), (0, "no_answer")]
    for wait in redelivery.WAITS:
        scene.later(wait)
    scene.later(86_400)
    assert len(scene.source.redeliveries) == 2 * askstore.MAX_ASKS
    assert ledger.STATS.asked == {(HOOK, "no_answer"): 2 * askstore.MAX_ASKS}
    assert hold_of(scene)[:2] == (None, 0)  # no answer holds no hook


def test_ten_passes_of_a_forbidden_answer_send_one_request(scene: Scene) -> None:
    """A `403` that is no rate limit (no `Retry-After`, points left) is `forbidden`, the hook's: the gap keeps its
    asks, the hook is held for `HOLD_SECONDS`, and ten passes send one request, not ten."""
    lost = scene.push(drop=True)
    scene.hooks.refuse = 403
    scene.source.answer_headers = {"x-ratelimit-remaining": "4999", "x-ratelimit-reset": "1"}
    scene.run()
    for _ in range(9):
        scene.later()
    assert len(scene.source.redeliveries) == 1
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 403, "forbidden")]
    assert gap_state(scene, lost.delivery.delivery_id)[0] == 0  # the gap's asks do not move
    held, holds, _address = hold_of(scene)
    assert holds == 1
    assert held is not None
    assert ledger.STATS.asked == {(HOOK, "forbidden"): 1}


@pytest.mark.parametrize(
    ("status", "headers", "outcome"),
    [
        (429, {"retry-after": "600"}, "rate_limited"),
        (429, {}, "rate_limited"),
        (403, {"retry-after": "600"}, "rate_limited"),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "REPLACED"}, "rate_limited"),
        (401, {}, "unauthorized"),
        (503, {"retry-after": "600"}, "server_error"),
        (500, {}, "server_error"),
    ],
)
def test_an_answer_of_the_hook_holds_the_hook_and_leaves_the_gap_s_asks(
    scene: Scene, status: int, headers: dict[str, str], outcome: str
) -> None:
    """The hook's answers end the pass's asks, take the gap's ask back and hold the hook - until GitHub's
    `Retry-After` or reset where it names one, else `HOLD_SECONDS`; the gap is asked again once the hold passed."""
    lost = {attempt.id: attempt for attempt in lost_ones(scene, 3)}
    now = scene.watch.hub.clock()
    if headers.get("x-ratelimit-reset") == "REPLACED":
        headers = {**headers, "x-ratelimit-reset": str(int(now.timestamp()) + 600)}
    scene.hooks.refuse = status
    scene.source.answer_headers = headers
    scene.run()
    assert len(scene.source.redeliveries) == 1
    [(delivery_id, attempt_id, found_status, found)] = asks(scene)
    assert (delivery_id, found_status, found) == (lost[attempt_id].delivery.delivery_id, status, outcome)
    assert gap_state(scene, delivery_id)[0] == 0
    held, holds, _address = hold_of(scene)
    wait = 600 if headers else redelivery.HOLD_SECONDS  # every case with headers names 600 seconds
    assert abs((held - now).total_seconds() - wait) <= 1
    assert holds == 1
    assert gap_state(scene, delivery_id)[1] == held  # the gap is due again when the hold ends
    scene.hooks.refuse = None
    scene.source.answer_headers = {}
    scene.watch.hub.clock.advance(wait - 2)
    scene.run()
    assert len(scene.source.redeliveries) == 1  # still held
    scene.later(3)
    assert len(scene.source.redeliveries) == 4  # the same gap again, then the other two
    assert hold_of(scene)[:2] == (None, 0)  # an accepted ask clears the hold


def test_the_hold_ends_at_its_time(scene: Scene) -> None:
    """A pass at the very time the hold ends asks again; one a moment before does not."""
    scene.push(drop=True)
    scene.hooks.refuse = 429
    scene.source.answer_headers = {"retry-after": "120"}
    scene.run()
    scene.hooks.refuse = None
    held = hold_of(scene)[0]
    scene.watch.hub.clock.advance((held - scene.watch.hub.clock()).total_seconds() - 0.001)
    scene.run()
    assert len(scene.source.redeliveries) == 1
    scene.later(0.001)
    assert scene.watch.hub.clock() == held
    assert len(scene.source.redeliveries) == 2


def test_github_s_failure_for_14_minutes_then_github_back_asks_the_gap_again_and_closes_it(scene: Scene) -> None:
    """The reviewer's probe: GitHub answers `503` for 14 minutes; the hook is held with a growing hold (5, 10 minutes),
    so it sends 2 requests in the 14 minutes, none of them an ask of the gap, and the first pass after GitHub is back
    asks the gap and the next one closes it."""
    lost = scene.push(drop=True)
    scene.hooks.refuse = 503
    start = scene.watch.hub.clock()
    while scene.watch.hub.clock() - start < timedelta(minutes=14):
        scene.later()
    assert len(scene.source.redeliveries) == 2  # at 0:30 and after the 5-minute hold; the 10-minute hold runs on
    assert gap_state(scene, lost.delivery.delivery_id)[0] == 0
    scene.hooks.refuse = None
    while gap_state(scene, lost.delivery.delivery_id)[2] is None:
        scene.later()
        assert scene.watch.hub.clock() - start < timedelta(minutes=20)
    assert gap_state(scene, lost.delivery.delivery_id)[:3][2] == "stored"
    assert [row[3] for row in asks(scene)] == ["server_error", "server_error", "asked"]


def test_an_accepted_ask_starts_the_holds_in_a_row_again_within_its_pass(scene: Scene) -> None:
    """After two holds in a row that ended, an ask GitHub accepts clears them, so an answer of the hook later in the
    same pass is the first hold in a row again: `HOLD_SECONDS`, not four times it (L2 of Review 2 at df355cbd)."""
    scene.run()
    scene.watch.desk.execute("UPDATE hub.gh_hook_health SET ask_holds = 2 WHERE hook = %s", HOOK)
    lost_ones(scene, 2)
    original = scene.source.redeliver

    def accepted_then_failing(attempt_id: int) -> listing.Answered:
        answer = original(attempt_id)
        scene.hooks.refuse = 503
        return answer

    scene.source.redeliver = accepted_then_failing  # type: ignore[method-assign]
    scene.later()
    assert [row[3] for row in asks(scene)] == ["asked", "server_error"]
    held, holds, _address = hold_of(scene)
    assert held == scene.watch.hub.clock() + timedelta(seconds=redelivery.HOLD_SECONDS)
    assert holds == 1


def test_a_retry_time_no_date_holds_is_recorded_with_the_longest_hold(scene: Scene) -> None:
    """GitHub names a time no date holds (a `Retry-After` of twelve digits): the answer is recorded and the hook held
    for `MAX_HOLD_SECONDS`, never an error that leaves the ask pending and the hook unheld (L4 of Review 2 at
    df355cbd)."""
    lost = scene.push(drop=True)
    scene.hooks.refuse = 503
    scene.source.answer_headers = {"retry-after": "999999999999"}
    scene.run()
    assert asks(scene) == [(lost.delivery.delivery_id, lost.id, 503, "server_error")]
    assert ledger.STATS.asked == {(HOOK, "server_error"): 1}
    held, holds, _address = hold_of(scene)
    assert held == scene.watch.hub.clock() + timedelta(seconds=redelivery.MAX_HOLD_SECONDS)
    assert holds == 1
    assert gap_state(scene, lost.delivery.delivery_id)[3] is False


def test_the_hold_grows_with_each_hold_in_a_row_up_to_its_longest() -> None:
    now = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    waits = [(redelivery.hold_until(None, holds, now) - now).total_seconds() for holds in range(6)]
    assert waits == [300, 600, 1200, 2400, 3600, 3600]
    assert redelivery.hold_until(None, 400, now) - now == timedelta(seconds=redelivery.MAX_HOLD_SECONDS)
    named = listing.Answered(429, now.timestamp() + 90, True)
    assert redelivery.hold_until(named, 3, now) == now + timedelta(seconds=90)
    far = listing.Answered(429, now.timestamp() + 86_400, True)
    assert redelivery.hold_until(far, 0, now) == now + timedelta(seconds=redelivery.MAX_HOLD_SECONDS)
    past = listing.Answered(429, now.timestamp() - 5, True)
    assert redelivery.hold_until(past, 0, now) == now + timedelta(seconds=redelivery.HOLD_SECONDS)
    exact = listing.Answered(429, now.timestamp(), True)
    assert redelivery.hold_until(exact, 0, now) == now + timedelta(seconds=redelivery.HOLD_SECONDS)


def test_a_redelivery_the_source_did_not_send_records_nothing_and_takes_the_ask_back(scene: Scene) -> None:
    lost = {attempt.id: attempt for attempt in lost_ones(scene, 2)}
    scene.source.redelivery_failure = "throttled"
    scene.run()
    assert asks(scene) == []
    [first] = scene.source.redeliveries
    assert ledger.STATS.asked == {(HOOK, "not_sent"): 1}
    assert scene.watch.desk.rows("SELECT max(asks) FROM hub.gh_delivery_gap")[0][0] == 0
    assert scene.watch.desk.rows("SELECT this_hour FROM hub.gh_redelivery_budget")[0][0] == 1  # the hour keeps it
    assert gap_state(scene, lost[first].delivery.delivery_id)[1] == scene.watch.hub.clock()  # due again at once
    scene.source.redelivery_failure = None
    scene.later()
    assert scene.source.redeliveries[1] == first  # the next pass asks it first


# --- step 2: the webhook's address ---


def test_nothing_is_asked_while_the_webhook_posts_elsewhere(scene: Scene) -> None:
    """The App's webhook's URL is not this hub's address: no ask, `foreign_address` on the hook and in the route; the
    address is read again only after `ADDRESS_SECONDS`, and once it points here the gap is asked."""
    lost = scene.push(drop=True)
    scene.hooks.configure(APP_ID, "https://elsewhere.invalid/hook", scene.secret)
    scene.run()
    scene.later()
    scene.later()
    assert scene.source.redeliveries == []
    assert scene.source.address_reads == 1
    assert hold_of(scene)[2] == "foreign_address"
    [hook] = mirror(scene)["hooks"]
    assert hook["redelivery"] == {"address": "foreign_address"}
    scene.hooks.configure(APP_ID, ADDRESS, scene.secret)
    scene.later(redelivery.ADDRESS_SECONDS)
    assert scene.source.address_reads == 2
    assert scene.source.redeliveries == [lost.id]
    assert hold_of(scene)[2] == "ours"


def test_a_failed_read_of_the_address_asks_nothing_until_a_read_finds_this_hub(scene: Scene) -> None:
    """A failed read asks nothing and counts as a read, so the next read waits `ADDRESS_SECONDS`;
    a failed read after a reading that found this hub ends that reading, so an expired reading
    authorizes no ask (L1 of Review 2)."""
    lost_ones(scene, 2)
    scene.source.address_failure = "timeout"
    scene.run()
    scene.later()
    scene.later()
    assert scene.source.redeliveries == []
    assert scene.source.address_reads == 1  # a failed read is not repeated every pass
    assert hold_of(scene)[2] is None
    scene.source.address_failure = None
    scene.later(redelivery.ADDRESS_SECONDS)
    assert scene.source.address_reads == 2
    assert len(scene.source.redeliveries) == 2
    scene.hooks.configure(APP_ID, "https://elsewhere.invalid/hook", scene.secret)  # unseen behind the failed reads
    scene.push(drop=True, after=f"{50:040x}")
    scene.source.address_failure = "timeout"
    scene.later(redelivery.ADDRESS_SECONDS)
    scene.later()
    scene.later()
    scene.later()
    assert len(scene.source.redeliveries) == 2  # the expired reading asks nothing
    assert scene.source.address_reads == 3
    assert hold_of(scene)[2] is None


@pytest.mark.parametrize("code", ["provider_busy", "throttled"])
def test_a_read_of_the_address_that_never_left_is_no_read_and_the_next_pass_reads_again(
    scene: Scene, code: str
) -> None:
    """A read that the provider's busy lock or the source's own hold kept from leaving records nothing: the hook keeps
    no failed-read mark, and the next pass reads the address and asks."""
    lost = lost_ones(scene, 2)
    scene.source.address_failure = code
    scene.run()
    assert scene.source.address_reads == 1
    assert scene.source.redeliveries == []
    [[read_at]] = scene.watch.desk.rows("SELECT address_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert read_at is None
    scene.source.address_failure = None
    scene.later()
    assert scene.source.address_reads == 2
    assert sorted(scene.source.redeliveries) == sorted(attempt.id for attempt in lost)


def test_a_job_without_this_hub_s_address_asks_nothing(scene: Scene) -> None:
    lost_ones(scene, 1)
    pool = scene.watch.hub.app.state.hub.pool
    ledger.pass_hook(pool, scene.source, scene.watch.hub.clock, redeliver=True, address=None)
    assert scene.source.redeliveries == []
    assert scene.source.address_reads == 0


def test_the_address_is_not_read_below_the_budget_floor(scene: Scene) -> None:
    lost_ones(scene, 1)
    scene.source.left = ledger.BUDGET_FLOOR + 1

    def drop() -> None:
        scene.source.left = ledger.BUDGET_FLOOR - 1

    scene.source.on_page = drop
    scene.run()
    assert scene.source.address_reads == 0
    assert scene.source.redeliveries == []


def test_a_walk_answered_past_the_deadline_reads_no_address_and_asks_nothing(scene: Scene) -> None:
    """The list answers after the pass's deadline: the pass starts no read of the address, and the
    next pass reads it and asks (L4 of Review 2)."""
    lost_ones(scene, 2)
    scene.source.on_page = lambda: scene.watch.hub.clock.advance(ledger.DEADLINE_SECONDS + 1)
    scene.run()
    assert scene.source.address_reads == 0
    assert scene.source.redeliveries == []
    scene.source.on_page = None
    scene.later()
    assert scene.source.address_reads == 1
    assert len(scene.source.redeliveries) == 2


# --- the App's budget ---


def test_no_redelivery_below_the_budget_floor_and_the_bound_of_a_pass_without_a_reading(scene: Scene) -> None:
    lost_ones(scene, 3)
    scene.run()  # the address is read with a reading of the budget
    scene.source.redeliveries.clear()
    lost_ones(scene, redelivery.PER_PASS + 1, start=10)
    scene.source.left = ledger.BUDGET_FLOOR + 1
    pages = scene.source.pages

    def drop() -> None:  # the budget falls below the floor after the list
        scene.source.left = ledger.BUDGET_FLOOR - 1

    scene.source.on_page = drop
    scene.later()
    assert scene.source.pages == pages + 1
    assert scene.source.redeliveries == []
    scene.source.on_page = None
    scene.source.left = None
    scene.later()
    assert len(scene.source.redeliveries) == redelivery.PER_PASS  # without a reading the bound of every pass


def test_without_a_reading_the_ledger_s_own_bound_counts_every_request_and_ends_the_asks(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One page, one read of the address and two redeliveries are the four requests of a bound of 4: the pass asks no
    more, the next one lists nothing and shows `throttled`, and an hour after the first request the rest is asked."""
    monkeypatch.setattr(ledger, "OWN_PER_HOUR", 4)
    scene.source.left = None
    lost_ones(scene, 3)
    scene.run()
    assert (scene.source.pages, scene.source.address_reads, len(scene.source.redeliveries)) == (1, 1, 2)
    scene.later()
    assert (scene.source.pages, len(scene.source.redeliveries)) == (1, 2)
    assert scene.health()["error"] == "throttled"
    assert "list_failed" in scene.reasons()
    scene.later(3600 - ledger.PASS_SECONDS)
    assert len(scene.source.redeliveries) == 3
    assert scene.health()["error"] is None
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert scene.reasons() == []  # the reading is still missing: no reason


def test_the_own_bound_leaves_no_room_for_the_address(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "OWN_PER_HOUR", 1)
    scene.source.left = None
    lost_ones(scene, 1)
    scene.run()
    assert (scene.source.pages, scene.source.address_reads) == (1, 0)
    assert scene.source.redeliveries == []


def test_a_provider_busy_at_every_third_ask_only_slows_the_redelivery(scene: Scene) -> None:
    """Another thread holds the provider's lock at every third ask, far more often than a token mint an hour and a
    verification every 300 seconds hold it: each such ask is taken back and ends its pass, the identity's hour keeps
    it, and 40 gaps still close within 11 minutes, inside the hour's bound."""
    at_hour(scene, 0)
    lost = lost_ones(scene, 40)
    original = scene.source.redeliver
    calls: list[int] = []

    def busy(attempt_id: int) -> listing.Answered:
        calls.append(attempt_id)
        if len(calls) % 3 == 0:
            raise listing.Failed("provider_busy")
        return original(attempt_id)

    scene.source.redeliver = busy  # type: ignore[method-assign]
    for _ in range(22):
        scene.later()
    assert scene.health()["open_failed"] == 0
    assert sorted(scene.source.redeliveries) == sorted(attempt.id for attempt in lost)
    not_sent = ledger.STATS.asked[(HOOK, "not_sent")]
    assert not_sent == len(calls) // 3
    [[this_hour]] = scene.watch.desk.rows("SELECT this_hour FROM hub.gh_redelivery_budget")
    assert this_hour == len(lost) + not_sent < redelivery.PER_HOUR


def busy_list(scene: Scene, seconds: float, per_hour: int = 6000) -> None:
    """Advance the clock by `seconds` while GitHub lists `per_hour` attempts an hour the hub holds: each answered `409`,
    the route's replay guard, so none is posted or stored."""
    count = round(seconds * per_hour / 3600)
    for _ in range(count):
        scene.watch.hub.clock.advance(seconds / count)
        payload = {"ref": "refs/heads/main"}
        scene.hooks.send(APP_ID, "push", payload, sink=lambda url, headers, body: 409, now=scene.now())


def test_without_a_reading_a_backlog_of_a_busy_hook_is_redelivered_at_the_designed_pace(scene: Scene) -> None:
    """GitHub never names the App's remaining budget, the hook lists 6 000 attempts an hour, also between the passes,
    and 90 deliveries are missing. A sweep needs 17 pages (990 seconds of the list): two passes, and the passes after
    it ask `PER_PASS` each until the next sweep, so every gap closes within 15 minutes. With one page and one ask a
    pass a walk hardly ever ended before the next sweep was due, and an hour of passes closed a handful."""
    scene.source.left = None
    busy_list(scene, 1)
    scene.run()
    busy_list(scene, 1000)
    lost = lost_ones(scene, 90)
    pages: list[int] = []
    while len(pages) < 3600 / ledger.PASS_SECONDS:
        before = scene.source.pages
        busy_list(scene, ledger.PASS_SECONDS)
        scene.run()
        pages.append(scene.source.pages - before)
        if scene.health()["open_failed"] == 0:
            break
    asked = scene.source.redeliveries
    figures = f"{len(asked)} asks in {len(pages)} passes, {scene.health()['open_failed']} gaps open"
    assert scene.health()["open_failed"] == 0, figures
    assert sorted(asked) == sorted(attempt.id for attempt in lost), figures  # each once
    assert len(pages) <= 30, figures  # 15 minutes: 23 passes of 4 asks and the open sweeps
    assert max(pages) == ledger.WALK_PAGES  # a sweep reads its pages at the pace of a pass with a reading
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert scene.health()["budget_unknown"] is True


# --- step 4: a wrong secret ---


def test_a_wrong_secret_is_asked_only_once_a_later_delivery_was_accepted(scene: Scene) -> None:
    """GitHub signs a redelivery with the hook's current secret: a `signature` gap is due only once the hook's list
    shows a later delivery accepted and stored, then it is asked and arrives."""
    refused = scene.push(secret=WRONG)
    assert refused.status_code == 401
    scene.run()
    assert scene.source.redeliveries == []
    assert gap_state(scene, refused.delivery.delivery_id)[:3] == (0, None, None)
    scene.watch.hub.clock.advance(1)
    scene.push()  # the secret works again
    scene.later()
    assert scene.source.redeliveries == [refused.id]
    scene.later()
    assert [row[3] for row in scene.gaps()] == ["stored"]
    assert scene.reasons() == []


def test_a_signature_gap_listed_after_the_arm_is_armed_by_the_accepted_delivery_already_known(scene: Scene) -> None:
    """GitHub lists a refused delivery only after a pass armed through a later accepted one: its new
    gap clears `armed_through`, so the next pass arms it by the accepted delivery it already knows
    and asks it (L2 of Review 2)."""
    late = scene.push(secret=WRONG, listed=False)
    assert late.status_code == 401
    scene.watch.hub.clock.advance(1)
    scene.push()  # accepted and stored, sent after the refused one
    scene.run()
    [armed] = scene.watch.desk.rows("SELECT armed_through FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert armed[0] is not None
    assert scene.source.redeliveries == []
    scene.hooks.publish(APP_ID)  # GitHub lists the refused delivery late
    scene.later()
    assert scene.source.redeliveries == [late.id]


def test_an_accepted_delivery_the_hub_did_not_store_arms_nothing(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another receiver's `2XX` proves nothing of this hub's secret: only a delivery the hub stored arms a gap."""
    refused = scene.push(secret=WRONG)
    scene.run()
    scene.watch.hub.clock.advance(1)
    monkeypatch.setattr(scene, "sink", lambda url, headers, body: 200)
    scene.push(after="c" * 40)
    monkeypatch.undo()
    scene.later()
    scene.later()
    assert refused.id not in scene.source.redeliveries
    assert scene.health()["open_signature"] == 1


def test_a_refused_attempt_of_a_stored_delivery_arms_nothing(scene: Scene) -> None:
    """Only an attempt GitHub lists accepted counts: a later attempt of a delivery the hub stored before, refused
    `401` because the secret went wrong since, proves nothing of the secret."""
    first = scene.push()
    scene.run()
    scene.hooks.configure(APP_ID, ADDRESS, WRONG)
    scene.watch.hub.clock.advance(1)
    refused = scene.push(after="c" * 40)
    assert refused.status_code == 401
    scene.watch.hub.clock.advance(1)
    again = scene.hooks.redeliver(APP_ID, first.id, sink=scene.sink, now=scene.now())  # a person's redelivery
    assert again == 202
    scene.later()
    scene.later()
    assert refused.id not in scene.source.redeliveries
    assert scene.health()["open_signature"] == 1


def test_a_signature_gap_asked_into_a_second_wrong_secret_waits_for_the_next_accepted_delivery(scene: Scene) -> None:
    """The secret is wrong again when the gap is asked: its redelivery is refused `401` again, and the gap is not due
    after its wait alone - without a delivery accepted since its ask it spends no ask; once the hook accepts a delivery
    again it is armed again (its wait passed), asked and closes."""
    refused = scene.push(secret=WRONG)
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push(after="b" * 40)  # the secret works
    scene.hooks.configure(APP_ID, ADDRESS, WRONG)  # and the redelivery meets a wrong secret again
    scene.later()
    assert scene.source.redeliveries == [refused.id]
    for _ in range(int(redelivery.WAITS[0] / ledger.PASS_SECONDS) + 2):
        scene.later()
    assert scene.source.redeliveries == [refused.id]  # its wait passed, but nothing was accepted since
    assert gap_state(scene, refused.delivery.delivery_id)[:2] == (1, None)
    scene.hooks.configure(APP_ID, ADDRESS, scene.secret)
    scene.watch.hub.clock.advance(1)
    scene.push(after="d" * 40)
    scene.later()
    assert scene.source.redeliveries == [refused.id, refused.id]
    scene.later()
    assert scene.gaps()[0][3] == "stored"


def test_a_signature_gap_whose_asks_are_spent_is_never_asked_again(scene: Scene) -> None:
    scene.push(after="b" * 40)  # the hook of before and after it is the same, so its content may be judged
    scene.watch.hub.clock.advance(1)
    refused = scene.push(secret=WRONG)
    scene.run()
    scene.hooks.refuse = 400
    for index in range(askstore.MAX_ASKS):
        scene.watch.hub.clock.advance(max(redelivery.WAITS))
        scene.push(after=f"{index + 1:040x}")  # each walk sees a later delivery accepted
        scene.later()
    assert len(asks(scene)) == gap_state(scene, refused.delivery.delivery_id)[0] == askstore.MAX_ASKS
    assert scene.source.reads == []
    scene.watch.hub.clock.advance(3600)
    scene.push(after=f"{99:040x}")
    scene.later()
    assert len(asks(scene)) == askstore.MAX_ASKS
    assert scene.source.reads == [refused.id]  # its content is read instead (`test_delivery_reserve`)


def test_signature_gaps_are_made_due_in_batches(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "BATCH", 2)
    monkeypatch.setattr(redelivery, "PER_PASS", 10)
    for index in range(5):
        scene.push(secret=WRONG, after=f"{index + 1:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert len(scene.source.redeliveries) == 5


def test_the_deadline_ends_the_making_due_of_signature_gaps(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "BATCH", 1)
    for index in range(3):
        scene.push(secret=WRONG, after=f"{index + 1:040x}")
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    armed: list[int] = []
    arm = askstore.arm_signature

    def slow(*args: Any) -> int:
        armed.append(arm(*args))
        scene.watch.hub.clock.advance(ledger.DEADLINE_SECONDS)  # the pass's deadline passes during the first
        return armed[-1]

    monkeypatch.setattr(askstore, "arm_signature", slow)
    scene.later()
    assert armed == [1]
    assert scene.source.redeliveries == []  # past the deadline nothing is asked either


def test_a_gap_of_s1a_s_version_is_never_asked(scene: Scene) -> None:
    """A gap opened before the migration of S1c has no attempt, so it is never due - a `signature` one never armed."""
    now = scene.watch.hub.clock()
    for delivery_id, reason in (("old-1", "failed"), ("old-2", "signature")):
        scene.watch.desk.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, http_status, reason, delivered_at, listed_at)"
            " VALUES (%s, %s, 0, %s, %s, %s)",
            HOOK,
            delivery_id,
            reason,
            now - timedelta(seconds=5),
            now,
        )
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    scene.later()
    assert scene.source.redeliveries == []
    assert gap_state(scene, "old-1")[:3] == (0, None, None)
    assert gap_state(scene, "old-2")[:3] == (0, None, None)


# --- what decides the gap otherwise ---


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


def test_a_walk_over_several_passes_asks_nothing_until_it_ended_and_its_import_closes_the_gaps(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's probe: a walk of three passes opens gaps on its first pages, then finds more than `MAX_MISSING`
    and asks for an import; none of its gaps was asked meanwhile."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 4)
    monkeypatch.setattr(ledger, "WALK_PAGES", 1)
    monkeypatch.setattr(listing, "PER_PAGE", 2)
    lost_ones(scene, 6)
    scene.run()
    assert len(scene.gaps()) == 2
    assert scene.health()["walk_cursor"] is not None
    scene.later()
    assert scene.source.redeliveries == []
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"import"}
    assert scene.source.redeliveries == []


def test_a_pending_import_asks_nothing(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """An import the deadline left unfinished is pending: the pass asks nothing until it is done."""
    monkeypatch.setattr(ledger, "MAX_MISSING", 1)
    lost_ones(scene, 2)
    drain = ledger._drain

    def unfinished(run: Any, how: str, step: Any, now: datetime) -> bool:
        return False if how == "import" else drain(run, how, step, now)

    monkeypatch.setattr(ledger, "_drain", unfinished)
    scene.run()
    assert scene.source.redeliveries == []
    assert {row[3] for row in scene.gaps()} == {None}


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

    def broken(attempt_id: int) -> listing.Answered:
        raise RuntimeError("broken")

    scene.source.redeliver = broken  # type: ignore[method-assign]
    assert scene.run()
    assert scene.health()["compared_at"] == scene.watch.hub.clock()
    assert scene.health()["lease_until"] is None
    assert ledger.STATS.asked == {(HOOK, "error"): 1}
    assert scene.reasons() == ["missing"]


def test_a_gap_take_finds_no_longer_open_ends_the_asks(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """`take` answers False for a gap closed or pending since `due` read it: nothing is sent, the pass asks no more."""
    lost_ones(scene, 2)
    taken: list[str] = []

    def gone(connection: Any, hook: str, gap: askstore.Due, **values: Any) -> bool:
        taken.append(gap.delivery_id)
        return False

    monkeypatch.setattr(askstore, "take", gone)
    scene.run()
    assert len(taken) == 1
    assert scene.source.redeliveries == []
    assert ledger.STATS.asked == {}


def test_the_deadline_ends_the_asks(scene: Scene) -> None:
    lost_ones(scene, 3)
    original = scene.source.redeliver

    def slow(attempt_id: int) -> listing.Answered:
        scene.watch.hub.clock.advance(ledger.DEADLINE_SECONDS)
        return original(attempt_id)

    scene.source.redeliver = slow  # type: ignore[method-assign]
    scene.run()
    assert len(scene.source.redeliveries) == 1


def _slow_take(scene: Scene, monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Let the first `take` end `seconds` after it started, as a slow transaction would."""
    original = askstore.take
    slowed: list[bool] = []

    def slow(connection: Any, hook: str, gap: askstore.Due, **values: Any) -> bool:
        taken = original(connection, hook, gap, **values)
        if not slowed:
            slowed.append(True)
            scene.watch.hub.clock.advance(seconds)
        return taken

    monkeypatch.setattr(askstore, "take", slow)


def test_a_take_that_ends_after_the_deadline_sends_nothing_and_takes_its_ask_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The take of a gap ends after the pass's deadline: no request leaves, the gap's ask is taken back and due again
    at once, the hub's log names `deadline`, and the next pass asks it (L1 of Review 2 at df355cbd, C2 at 7d39d265)."""
    lost_ones(scene, 2)
    _slow_take(scene, monkeypatch, ledger.DEADLINE_SECONDS)
    with caplog.at_level(logging.WARNING, logger="agent_hub.deliveryledger"):
        scene.run()
    assert f"hook={HOOK} redelivery not sent (deadline)" in caplog.text
    assert scene.source.redeliveries == []
    assert ledger.STATS.asked == {(HOOK, "not_sent"): 1}
    [[most, pending]] = scene.watch.desk.rows("SELECT max(asks), bool_or(ask_pending) FROM hub.gh_delivery_gap")
    assert (most, pending) == (0, False)
    scene.later()
    assert len(scene.source.redeliveries) == 2


def test_a_reading_of_the_address_that_ends_during_the_take_sends_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A pass starts a second before its reading of the address ends and its take ends after it: no request leaves
    on the ended reading, the ask is taken back, the hub's log names `address_expired`, and the next pass reads the
    address again and asks (L1 of Review 2 at df355cbd, C2 at 7d39d265)."""
    lost_ones(scene, redelivery.PER_PASS + 1)
    scene.run()
    assert len(scene.source.redeliveries) == redelivery.PER_PASS
    [[read_at]] = scene.watch.desk.rows("SELECT address_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    ends = read_at + timedelta(seconds=redelivery.ADDRESS_SECONDS)
    scene.watch.hub.clock.advance((ends - scene.watch.hub.clock()).total_seconds() - 1)
    _slow_take(scene, monkeypatch, 2)
    with caplog.at_level(logging.WARNING, logger="agent_hub.deliveryledger"):
        scene.run()
    assert f"hook={HOOK} redelivery not sent (address_expired)" in caplog.text
    assert len(scene.source.redeliveries) == redelivery.PER_PASS
    assert ledger.STATS.asked[(HOOK, "not_sent")] == 1
    assert scene.source.address_reads == 1
    scene.later()
    assert scene.source.address_reads == 2
    assert len(scene.source.redeliveries) == redelivery.PER_PASS + 1


# --- what the operator sees ---


def test_the_route_shows_the_asks_of_each_gap_the_hold_and_the_budgets(scene: Scene) -> None:
    scene.hooks.refuse = 400
    lost = scene.push(drop=True)
    scene.run()
    body = mirror(scene)
    [hook] = body["hooks"]
    assert hook["redelivery"] == {"address": "ours"}
    [gap] = body["gaps"]
    assert gap["delivery_id"] == lost.delivery.delivery_id
    assert gap["asks"] == 1
    assert "ask_at" in gap
    [budget] = body["budgets"]
    assert (budget["identity"], budget["this_hour"], budget["last_hour"]) == (HOOK, 1, 0)
    for wait in redelivery.WAITS:
        scene.later(wait)
    [gap] = mirror(scene)["gaps"]
    assert gap["asks"] == askstore.MAX_ASKS
    assert "ask_at" in gap  # the read of its content
    scene.push(drop=True, after="e" * 40)
    scene.hooks.refuse = 503
    scene.later()
    [hook] = mirror(scene)["hooks"]
    assert set(hook["redelivery"]) == {"address", "held_until"}
    scene.watch.hub.clock.advance(redelivery.HOLD_SECONDS)
    [hook] = mirror(scene)["hooks"]
    assert hook["redelivery"] == {"address": "ours"}  # a hold that ended is no longer shown


def test_the_textfile_shows_the_redeliveries_from_zero(scene: Scene) -> None:
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    for outcome in redelivery.ASK_OUTCOMES:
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
    monkeypatch.setattr(sources, "webhook_address", lambda config: ADDRESS)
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


# --- the functions and the bounds ---


def test_the_bounds_are_pinned() -> None:
    """The bounds of the module docstring, reasoned against GitHub's secondary limits (80 content writes a minute,
    500 an hour per identity): `PER_HOUR` in the estimated rolling hour lets a real 60 minutes hold fewer than
    `2 * PER_HOUR` (`test_asks_late_in_an_hour_reach_the_worst_case_of_the_estimate`), and at a run every 30 seconds
    the asks of an hour take 30 minutes, so the worst case is `1.5 * PER_HOUR`; both stay below 500."""
    assert redelivery.PER_PASS == 4
    assert redelivery.PER_HOUR == 240
    assert redelivery.WAITS == (120, 900, 7200, 43200)
    assert askstore.MAX_ASKS == 5 == len(redelivery.WAITS) + 1
    assert sum(redelivery.WAITS) < ledger.WINDOW_SECONDS
    assert (redelivery.HOLD_SECONDS, redelivery.MAX_HOLD_SECONDS, redelivery.ADDRESS_SECONDS) == (300, 3600, 3600)
    assert (redelivery.CONTENT_SECONDS, redelivery.CONTENT_AGAIN_SECONDS) == (900, 3600)
    assert redelivery.CONTENT_SECONDS > ledger.LATE_SECONDS  # what the last ask brought is listed and compared before
    assert redelivery.SENT_CODES == ("timeout", "unreachable", "invalid_answer")
    assert redelivery.HOOK_OUTCOMES == ("rate_limited", "unauthorized", "forbidden", "server_error")
    assert redelivery.PER_PASS * 60 / ledger.PASS_SECONDS <= 80 / 4  # a quarter of a minute's limit
    assert redelivery.PER_HOUR <= 500 / 2  # fewer than 2 * PER_HOUR in any 60 minutes
    assert redelivery.PER_HOUR / (redelivery.PER_PASS * 60 / ledger.PASS_SECONDS) == 30  # minutes for an hour's asks
    assert redelivery.PER_HOUR * 3 / 2 < 500  # the worst case at that pace, 360
    assert ledger.OWN_PER_HOUR == 1560 + 480 == 2040  # the most pages of an hour and its redeliveries' ceiling
    # however often the job changes hands: 125 passes at most 29 seconds apart meet an hour, each with 13 pages
    assert ledger.HANDED_PER_HOUR == 125 * (13 + redelivery.PER_PASS) == 2125
    assert ledger.HANDED_PER_HOUR - 125 * 13 >= 2 * redelivery.PER_HOUR + 2  # an hour's redeliveries, two addresses
    assert 5000 - ledger.HANDED_PER_HOUR >= 2 * ledger.BUDGET_FLOOR  # the room of the mints and the verification


@pytest.mark.parametrize(("asked", "expected"), [(0, 120), (1, 900), (2, 7200), (3, 43200), (4, 900)])
def test_the_waits_of_a_gap_and_its_last_ask(asked: int, expected: int) -> None:
    now = datetime(2026, 12, 23, 10, 17, 5, 123, tzinfo=UTC)
    assert redelivery.next_ask(asked, now) == now + timedelta(seconds=expected)


def test_the_hour_and_its_rest() -> None:
    now = datetime(2026, 12, 23, 10, 15, 0, 7, tzinfo=UTC)
    assert redelivery.hour_of(now) == datetime(2026, 12, 23, 10, tzinfo=UTC)
    assert redelivery.rest_of(now.replace(microsecond=0)) == 0.75
    assert redelivery.rest_of(datetime(2026, 12, 23, 10, tzinfo=UTC)) == 1.0


def test_the_outcome_of_github_s_answer() -> None:
    def outcome(status: int, **headers: str) -> str:
        return listing.asked(listing.answered(status, {k.replace("_", "-"): v for k, v in headers.items()}, 100.0))

    assert [outcome(status) for status in (200, 201, 202, 203, 404, 422, 429, 401, 403, 500, 503, 400, 0)] == [
        "asked",
        "asked",
        "asked",
        "refused",
        "gone",
        "gone",
        "rate_limited",
        "unauthorized",
        "forbidden",
        "server_error",
        "server_error",
        "refused",
        "refused",
    ]
    assert outcome(403, retry_after="60") == "rate_limited"
    assert outcome(403, x_ratelimit_remaining="0", x_ratelimit_reset="900") == "rate_limited"
    assert outcome(403, x_ratelimit_remaining="1", x_ratelimit_reset="900") == "forbidden"
    assert listing.answered(429, {"retry-after": "60"}, 100.0) == listing.Answered(429, 160.0, True)
    assert listing.answered(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "900"}, 100.0) == (
        listing.Answered(403, 900.0, True)
    )
    assert listing.answered(503, {"retry-after": "x"}, 100.0) == listing.Answered(503, None, False)
    assert listing.answered(403, {"x-ratelimit-remaining": "0"}, 100.0) == listing.Answered(403, None, True)
    assert listing.answered(200, {"retry-after": "1" * 13}, 100.0) == listing.Answered(200, None, False)
    assert listing.attempts_path(12) == "/app/hook/deliveries/12/attempts"


# --- the statements' conditions against the database ---


def _gap(scene: Scene, delivery_id: str, **values: Any) -> None:
    now = scene.watch.hub.clock()
    row = {
        "reason": "signature",
        "delivered_at": now - timedelta(seconds=60),
        "attempt_id": 7,
        "asks": 0,
        "asked_at": None,
        "ask_at": None,
        "closed_at": None,
        "closed_by": None,
        **values,
    }
    if row["asks"] > 0 and row["asked_at"] is None:
        row["asked_at"] = now - timedelta(hours=2)  # long before every accepted delivery of these tests
    scene.watch.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, http_status, reason, delivered_at, listed_at, attempt_id,"
        " asks, asked_at, ask_at, closed_at, closed_by) VALUES (%s, %s, 401, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        HOOK,
        delivery_id,
        row["reason"],
        row["delivered_at"],
        now,
        row["attempt_id"],
        row["asks"],
        row["asked_at"],
        row["ask_at"],
        row["closed_at"],
        row["closed_by"],
    )


def _armed(scene: Scene, accepted: datetime) -> set[str]:
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        askstore.arm_signature(connection, HOOK, accepted, scene.watch.hub.clock(), redelivery.WAITS)
    return {
        str(row[0])
        for row in scene.watch.desk.rows("SELECT delivery_id FROM hub.gh_delivery_gap WHERE ask_at IS NOT NULL")
    }


def test_recover_pending_records_one_batch_a_statement(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each statement records exactly a batch of the hook's pending asks while one is left, none of them twice."""
    monkeypatch.setattr(store, "BATCH", 2)
    scene.run()
    for name in ("one", "two", "three"):
        _gap(scene, name, reason="failed", asks=1)
    scene.watch.desk.execute("UPDATE hub.gh_delivery_gap SET ask_pending = true")
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        assert [askstore.recover_pending(connection, HOOK) for _ in range(3)] == [2, 1, 0]
    recorded = scene.watch.desk.rows("SELECT delivery_id, http_status, outcome FROM hub.gh_redelivery ORDER BY 1")
    assert recorded == [(name, 0, "unrecorded") for name in ("one", "three", "two")]
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_delivery_gap WHERE ask_pending") == [(0,)]


def test_arm_signature_takes_only_what_is_still_to_arm(scene: Scene) -> None:
    """Sent strictly before the accepted delivery, asked strictly before it, with an attempt, asks left, open."""
    scene.run()
    now = scene.watch.hub.clock()
    accepted = now - timedelta(seconds=30)
    _gap(scene, "before", delivered_at=accepted - timedelta(seconds=1))
    _gap(scene, "same", delivered_at=accepted)
    _gap(scene, "after", delivered_at=accepted + timedelta(seconds=1))
    _gap(scene, "no-attempt", attempt_id=None)
    _gap(scene, "spent", asks=askstore.MAX_ASKS - 1 + 1)
    _gap(scene, "last", asks=askstore.MAX_ASKS - 1)
    _gap(scene, "asked-before", asks=1, asked_at=accepted - timedelta(seconds=1))
    _gap(scene, "asked-same", asks=1, asked_at=accepted)
    _gap(scene, "closed", closed_at=now, closed_by="import")
    _gap(scene, "failed", reason="failed")
    assert _armed(scene, accepted) == {"before", "last", "asked-before"}


def test_arm_signature_takes_the_newest_gaps_first(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch arms the newest `signature` gaps sent before the accepted delivery first: they are the ones GitHub
    keeps longest in its three days, and the older ones follow in the next statements."""
    monkeypatch.setattr(store, "BATCH", 2)
    scene.run()
    now = scene.watch.hub.clock()
    for seconds, name in ((30, "old"), (20, "middle"), (10, "new")):
        _gap(scene, name, delivered_at=now - timedelta(seconds=seconds))
    assert _armed(scene, now) == {"middle", "new"}
    assert _armed(scene, now) == {"old", "middle", "new"}


def test_arm_signature_keeps_the_wait_of_a_gap_s_last_ask(scene: Scene) -> None:
    scene.run()
    now = scene.watch.hub.clock()
    _gap(scene, "fresh")
    _gap(scene, "waiting", asks=1, asked_at=now - timedelta(seconds=60))
    _gap(scene, "waited", asks=2, asked_at=now - timedelta(seconds=redelivery.WAITS[1] + 1))
    _armed(scene, now)
    rows = dict(scene.watch.desk.rows("SELECT delivery_id, ask_at FROM hub.gh_delivery_gap WHERE ask_at IS NOT NULL"))
    assert rows["fresh"] == now
    assert rows["waiting"] == now - timedelta(seconds=60) + timedelta(seconds=redelivery.WAITS[0])
    assert rows["waited"] == now


def test_the_arm_runs_once_per_accepted_delivery(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once an arm armed fewer than a batch, `armed_through` keeps the accepted delivery and the next passes arm
    nothing until a newer one is accepted."""
    scene.push(secret=WRONG)
    scene.run()
    scene.watch.hub.clock.advance(1)
    scene.push()
    calls: list[datetime] = []
    arm = askstore.arm_signature

    def counted(connection: Any, hook: str, accepted: datetime, now: datetime, waits: tuple[int, ...]) -> int:
        calls.append(accepted)
        return arm(connection, hook, accepted, now, waits)

    monkeypatch.setattr(askstore, "arm_signature", counted)
    scene.later()
    assert len(calls) == 1
    [armed] = scene.watch.desk.rows("SELECT armed_through, accepted_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert armed[0] == calls[0] == armed[1]  # the accepted delivery is kept on the hook's row for later passes
    scene.later()  # the redelivery itself arrived and is listed accepted: a newer accepted delivery
    assert len(calls) == 2
    scene.later()
    scene.later()
    assert len(calls) == 2  # nothing newer accepted: no arm
    scene.watch.hub.clock.advance(1)
    scene.push(after="f" * 40)
    scene.later()
    assert len(calls) == 3


def test_the_accepted_delivery_on_the_hook_s_row_only_moves_forward(scene: Scene) -> None:
    """A walk that saw no accepted delivery, or an older one, keeps the newest one on the hook's row (`end_walk`)."""
    scene.run()
    now = scene.watch.hub.clock()

    def end(accepted: datetime | None) -> Any:
        with scene.watch.hub.app.state.hub.pool.connection() as connection:
            store.end_walk(
                connection,
                HOOK,
                through_at=now,
                sweep=False,
                import_reason=None,
                import_since=None,
                import_before=None,
                first_floor=None,
                budget_unknown=False,
                consumed=now,
                now=now,
                accepted_at=accepted,
            )
        return scene.watch.desk.rows("SELECT accepted_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)[0][0]

    assert end(now - timedelta(seconds=5)) == now - timedelta(seconds=5)
    assert end(None) == now - timedelta(seconds=5)
    assert end(now - timedelta(seconds=9)) == now - timedelta(seconds=5)
    assert end(now) == now


def test_only_a_new_signature_gap_clears_armed_through(scene: Scene) -> None:
    """`open_gaps` clears the hook's `armed_through` in the statement that opens a new `signature`
    gap, and keeps it for a `failed` gap and for a `signature` gap it already holds (L2 of Review 2)."""
    scene.run()
    now = scene.watch.hub.clock()
    scene.watch.desk.execute("UPDATE hub.gh_hook_health SET armed_through = %s WHERE hook = %s", now, HOOK)

    def opened(delivery_id: str, attempt_id: int, status: int, reason: str) -> tuple[list[str], Any]:
        attempt = listing.Attempt(attempt_id, delivery_id, now, False, status, "push", None, None, None)
        with scene.watch.hub.app.state.hub.pool.connection() as connection:
            found = store.open_gaps(connection, HOOK, [(attempt, reason)], now)
        [armed] = scene.watch.desk.rows("SELECT armed_through FROM hub.gh_hook_health WHERE hook = %s", HOOK)
        return found, armed[0]

    assert opened("lost", 801, 502, "failed") == (["failed"], now)
    assert opened("refused", 802, 401, "signature") == (["signature"], None)
    scene.watch.desk.execute("UPDATE hub.gh_hook_health SET armed_through = %s WHERE hook = %s", now, HOOK)
    assert opened("refused", 802, 401, "signature") == ([], now)  # held already: no new gap


def test_due_reads_in_the_order_the_gaps_became_due_then_by_id(scene: Scene) -> None:
    scene.run()
    now = scene.watch.hub.clock()
    _gap(scene, "first", reason="failed", ask_at=now - timedelta(seconds=5))
    _gap(scene, "second", reason="failed", ask_at=now - timedelta(seconds=9))
    _gap(scene, "third", reason="failed", ask_at=now - timedelta(seconds=9))
    _gap(scene, "later", reason="failed", ask_at=now + timedelta(seconds=1))
    _gap(scene, "closed", reason="failed", ask_at=now - timedelta(seconds=99), closed_at=now, closed_by="stored")
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        found = askstore.due(connection, HOOK, now, 10)
    assert [gap.delivery_id for gap in found] == ["second", "third", "first"]


def test_an_answer_never_changes_a_closed_gap(scene: Scene) -> None:
    """`answered` changes only an open gap with its ask pending: a gap the walk closed meanwhile stays closed, and a
    gap whose ask is no longer pending (recorded `unrecorded` by a later pass) keeps its ask."""
    scene.run()
    now = scene.watch.hub.clock()
    _gap(scene, "closed", reason="failed", asks=1, closed_at=now, closed_by="stored")
    _gap(scene, "recorded", reason="failed", asks=1)
    scene.watch.desk.execute("UPDATE hub.gh_delivery_gap SET ask_pending = true WHERE delivery_id = 'closed'")
    for delivery_id in ("closed", "recorded"):
        gap = askstore.Due(delivery_id, 7, 1, None, "failed")
        with scene.watch.hub.app.state.hub.pool.connection() as connection:
            closed = askstore.answered(
                connection,
                HOOK,
                gap,
                outcome="gone",
                status=404,
                sent_at=now,
                back=True,
                resume=now,
                hold=None,
                note_hook=False,
                log=True,
                now=now,
            )
        assert closed == []
    rows = scene.watch.desk.rows(
        "SELECT delivery_id, asks, closed_by, ask_pending FROM hub.gh_delivery_gap"
        " WHERE delivery_id IN ('closed', 'recorded') ORDER BY delivery_id"
    )
    assert [tuple(row) for row in rows] == [("closed", 1, "stored", True), ("recorded", 1, None, False)]


def test_take_counts_nothing_for_a_closed_or_pending_gap(scene: Scene) -> None:
    scene.run()
    now = scene.watch.hub.clock()
    _gap(scene, "closed", reason="failed", closed_at=now, closed_by="stored")
    _gap(scene, "pending", reason="failed", asks=1)
    scene.watch.desk.execute("UPDATE hub.gh_delivery_gap SET ask_pending = true WHERE delivery_id = 'pending'")
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        for delivery_id in ("closed", "pending"):
            assert not askstore.take(
                connection,
                HOOK,
                askstore.Due(delivery_id, 7, 0, None, "failed"),
                identity=HOOK,
                bound=5,
                next_at=None,
                hour=redelivery.hour_of(now),
                rest=1.0,
                now=now,
            )
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_redelivery_budget")[0][0] == 0


def test_the_partial_index_holds_max_asks() -> None:
    """The index `gh_delivery_gap_to_arm` of the migration names `askstore.MAX_ASKS`."""
    from pathlib import Path  # noqa: PLC0415

    import agent_hub  # noqa: PLC0415

    migration = Path(agent_hub.__file__).parent / "db/migrations/20261223202833_github_delivery_redelivery.sql"
    text = migration.read_text()
    assert f"asks < {askstore.MAX_ASKS}" in text
    assert "gh_delivery_gap_to_arm" in text
