"""U-HUB-delivery-reserve (ADR-2032, amendment of 2026-12-31): a lost delivery never leaves its gap open for good.

The scene of `test_delivery_redelivery` (the double's App webhook posting into the hub's real webhook route, the ledger
reading GitHub's list through `DoubleSource`, the redelivery on). A gap whose delivery the route refuses for good in a
later attempt closes `settled` with that reason; one whose asks are spent is closed by the read of its content: taken in
through the route's checks, refused by them, held already, or without a content, where the repository is read once more
(`agent_hub.deliveryledger.contents`). Meanwhile it holds the builds of its own repository alone
(`agent_hub.automerge.mirrored.gapless`; the build itself is in `test_mirrored`).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun
from agent_hub.automerge import mirrored
from agent_hub.deliveryledger import askstore, contents, ledger, listing, redelivery, signing, store
from agent_hub.ghmirror import cireports, losses, sessionread
from agent_hub.mirror import duty
from agent_hub.mirror.link import Link
from agent_hub.pulls import queue
from agent_hub.webhooks import intake
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_delivery_ledger import (
    ADDRESS,
    APP_ID,
    HOOK,
    SHA,
    Scene,
    _passes_with_traffic,
)
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_webhooks import (
    BOUND,
    app_push,
    bind,
    counts,
    create,
    create_app,
    repo,
    secret_of,
)

OWN, FOREIGN = 7, 8
"""GitHub's IDs of the repository the hub reads (`repo`) and of one of an owner whose deliveries it refuses."""
DAY = 86_400


@pytest.fixture
def stats(monkeypatch: pytest.MonkeyPatch) -> Iterator[ledger.Stats]:
    """The process's counts, what it knows of the gaps of the version before and the repositories it had read again,
    fresh for each test."""
    monkeypatch.setattr(redelivery, "ARMED", set())
    monkeypatch.setattr(contents, "READ", {})
    previous = ledger.STATS
    ledger.STATS = ledger.Stats()
    yield ledger.STATS
    ledger.STATS = previous


@pytest.fixture
def scene(watch: Watch, stats: ledger.Stats) -> Scene:
    """The shape of production: the App's webhook signed with an `owner` hook's secret, and no `app` hook at all. An
    `app` hook is in `test_a_content_of_an_app_hook_needs_a_bound_installation`."""
    del stats
    found = Scene(watch, secret_of(create(admin(watch), "DFX-Org")))
    found.redeliver = True
    return found


def only_hook(scene: Scene) -> UUID:
    """The hub's only hook, which signs the App's webhook."""
    [[found]] = scene.watch.desk.rows("SELECT id FROM hub.github_hook")
    return UUID(str(found))


def hook_of(scene: Scene, attempt: Any) -> UUID:
    """The hub's hook the stored delivery of `attempt` names."""
    [[found]] = scene.watch.desk.rows(
        "SELECT hook_id FROM hub.github_delivery_raw WHERE delivery_id = %s", attempt.delivery.delivery_id
    )
    return UUID(str(found))


class Queue:
    """The pull reader's queue as the ledger fills it."""

    def __init__(self) -> None:
        self.keys: list[tuple[queue.Key, str]] = []

    def enqueue(self, key: queue.Key, reason: str) -> bool:
        self.keys.append((key, reason))
        return True


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> Queue:
    found = Queue()
    monkeypatch.setattr(queue, "QUEUE", found)
    return found


def foreign(scene: Scene, status: int = 502) -> Any:
    """A push of a repository whose owner the route refuses, answered `status` on its first try: the hub was away."""
    other = repo("Other-Org")
    other.id = FOREIGN
    payload = gh.push(other, "refs/heads/main", "0" * 40, SHA, 1000)
    return scene.hooks.send(APP_ID, "push", payload, sink=lambda *_: status, now=scene.now())


def proven(scene: Scene, repository: int) -> bool:
    """Whether the ledger lets the mirror answer a build of the repository."""
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        return mirrored.gapless(connection, (HOOK,), repository, scene.watch.hub.clock()) is not None


def before(scene: Scene) -> Any:
    """A delivery the hub accepts, a second before what follows: GitHub's times have whole seconds, and only an accepted
    delivery of another second shows which hook signed (`signing`)."""
    came = scene.push(after="b" * 40)
    scene.watch.hub.clock.advance(1)
    return came


def spend(scene: Scene, *lost: Any, after: bool = True) -> None:
    """The gaps of `lost` as the version before the read of the content left them: every ask made long ago, due for
    nothing. With `after` the hub accepts a delivery a second after them, so together with `before` the hook that signs
    the App's webhook is proven for them."""
    if after:
        scene.watch.hub.clock.advance(1)
        assert scene.push(after="e" * 40).status_code == 200
    scene.redeliver = False
    scene.run()
    for attempt in lost:
        scene.watch.desk.execute(
            "UPDATE hub.gh_delivery_gap SET asks = %s, asked_at = %s, ask_at = NULL WHERE delivery_id = %s",
            askstore.MAX_ASKS,
            scene.watch.hub.clock(),
            attempt.delivery.delivery_id,
        )
    scene.redeliver = True
    scene.watch.hub.clock.advance(redelivery.CONTENT_SECONDS)


def lost_one(scene: Scene, **more: Any) -> Any:
    """An own delivery that never came, its asks spent, between two the hub stored through its webhook."""
    before(scene)
    lost = scene.push(drop=True, **more)
    spend(scene, lost)
    return lost


def listed(scene: Scene, repository: int = OWN) -> UUID:
    """The core repository of GitHub's ID `repository`; its row's ID."""
    found = uuid4()
    scene.watch.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at) VALUES (%s, %s, %s, %s, now())",
        found,
        uuid4(),
        f"dfx-org/read-{repository}",
        repository,
    )
    return found


def due_at(scene: Scene, lost: Any) -> Any:
    [[found]] = scene.watch.desk.rows(
        "SELECT ask_at FROM hub.gh_delivery_gap WHERE delivery_id = %s", lost.delivery.delivery_id
    )
    return found


# --- the production case ---


def test_a_delivery_the_route_refuses_when_it_is_sent_again_closes_settled(scene: Scene) -> None:
    """GitHub's first try met a hub that was away (`502`); every redelivery reaches the route, which refuses the owner
    (`403`). Red before 2026-12-31: the gap stayed open `failed` until it expired, and held every build of the hub."""
    lost = foreign(scene)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, None)]
    assert scene.source.redeliveries == [lost.id]
    assert proven(scene, OWN)  # a build of another repository stays on the mirror throughout
    assert not proven(scene, FOREIGN)
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "owner", 502, "settled")]
    assert proven(scene, OWN)
    assert proven(scene, FOREIGN)
    assert scene.reasons() == []
    assert scene.health()["open_failed"] == 0  # counted by the reason it had while it was open
    assert ledger.STATS.closed == {(HOOK, "settled"): 1}
    scene.later(DAY)
    assert scene.source.redeliveries == [lost.id]
    assert scene.source.reads == []


def test_a_gap_whose_asks_were_spent_before_closes_settled_without_anybody(scene: Scene) -> None:
    """The production case: every ask spent, refused `403` each time, the hook accepting others before and after, and a
    day later no walk reaches back to any of those attempts. The read of the content closes the gaps."""
    before(scene)
    lost = [foreign(scene) for _ in range(redelivery.PER_PASS + 2)]
    spend(scene, *lost)
    scene.watch.hub.clock.advance(DAY)
    assert scene.health()["open_failed"] == len(lost)
    scene.run()
    assert scene.health()["open_failed"] == 2  # a pass reads at most `PER_PASS`
    assert proven(scene, OWN)
    scene.later()
    assert {row[1:] for row in scene.gaps()} == {("owner", 502, "settled")}
    assert scene.health()["open_failed"] == 0
    assert scene.source.redeliveries == []
    assert sorted(scene.source.reads) == [attempt.id for attempt in lost]
    assert ledger.STATS.contents == {(HOOK, contents.REFUSED): len(lost)}
    assert counts(scene.watch)[("refused", "owner")] == len(lost)
    assert scene.stored() == 2


def mirror_holds(scene: Scene, repository: int) -> None:
    """The mirror holds the repository with GitHub's ID `repository`: a delivery of it was stored and projected."""
    scene.watch.desk.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%s, 'dfx-org', 70, 'dfx-org', %s, false, false, false,"
        " 'main', sha256('r'), 1, now(), now(), 'delivery')",
        repository,
        f"dfx-org/read-{repository}",
    )


def lost_for(scene: Scene, repository: int) -> bool:
    """Whether the readers of the mirror count a lost push of the repository (`ghmirror.losses`)."""
    since = scene.watch.hub.clock() - timedelta(days=3)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        return losses.lost(connection, repository, ("push",), since)


def test_a_later_refusal_for_the_owner_hides_no_loss_of_a_repository_the_mirror_holds(scene: Scene) -> None:
    """The first try failed and a later one is refused `403`, as while a binding is missing, for a repository the hub
    reads: the delivery is lost and stays a loss. Red before 2027-01-01: the gap closed `settled` with the reason
    `owner`, which the readers of losses leave out, so a lost failed check hid behind a newer pass of its name."""
    mirror_holds(scene, FOREIGN)
    lost = foreign(scene)
    scene.run()
    assert not proven(scene, FOREIGN)
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "expired")]
    assert lost_for(scene, FOREIGN)
    assert not lost_for(scene, OWN)
    assert scene.health()["open_failed"] == 0
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}


def test_a_refused_content_hides_no_loss_of_a_repository_the_mirror_holds(scene: Scene, reader: Queue) -> None:
    """The same once every ask is spent and the read of the content is refused for the owner: the gap closes `expired`
    with the reason it had, the loss counts and the repository is read once more. Red before 2027-01-01 as above."""
    mirror_holds(scene, FOREIGN)
    found = listed(scene, FOREIGN)
    before(scene)
    lost = foreign(scene)
    spend(scene, lost)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "expired")]
    assert lost_for(scene, FOREIGN)
    assert scene.health()["open_failed"] == 0
    assert ledger.STATS.contents == {(HOOK, contents.REFUSED): 1}
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}
    assert counts(scene.watch)[("refused", "owner")] == 1
    assert reader.keys == [(queue.Key.repo(found), "reconcile")]


@pytest.mark.parametrize("spent", [False, True])
def test_a_refusal_for_the_owner_hides_no_loss_of_a_delivery_that_names_no_repository(
    scene: Scene, owner: psycopg.Connection[Any], reader: Queue, spent: bool
) -> None:
    """GitHub's list named no repository for the lost delivery, so nobody knows whose it is: refused for its owner, by a
    listed attempt or by the read of its content (`spent`), it stays a loss, for every repository. Red before
    2027-01-01: it closed `settled` with the reason `owner` and was no loss for the readers of `ghmirror.losses`."""
    if spent:
        before(scene)
    lost = foreign(scene)
    if spent:
        spend(scene, lost)
    else:
        scene.run()
    owner.execute("UPDATE hub.gh_delivery_gap SET repository_id = NULL")  # the hub's writer may not
    if spent:
        scene.run()
    else:
        scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "expired")]
    assert lost_for(scene, OWN)
    assert lost_for(scene, FOREIGN)
    assert scene.health()["open_failed"] == 0
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}
    assert reader.keys == []  # no repository to read again: the regular reconciliation reads every one


def test_a_refusal_for_the_owner_of_a_repository_the_mirror_does_not_hold_is_no_loss(scene: Scene) -> None:
    """The production case stays: the hub does not read that repository, so nothing of it is lost for a reader."""
    lost = foreign(scene)
    scene.run()
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "owner", 502, "settled")]
    assert not lost_for(scene, FOREIGN)


def refused(scene: Scene, event: str, action: str | None = None, *, listed: bool = True) -> Any:
    """A delivery of a repository of another owner, which the route itself refuses (`403`) on GitHub's first try: a
    check run that failed, a check suite of `action` (one that completed failed), else the event's plain payload."""
    other = repo("Other-Org")
    other.id = FOREIGN
    if event == "check_run":
        payload = gh.check_run(other, CheckRun(1, "test", SHA, "completed", "failure"), "completed", 1000)
    elif event == "check_suite" and action is not None:
        payload = gh.check_suite(other, SHA, action, 1000, conclusion="failure" if action == "completed" else None)
    else:
        payload = gh.event_payload(event, other, action)
    found = scene.hooks.send(APP_ID, event, payload, sink=scene.sink, now=scene.now(), listed=listed)
    assert found is not None
    assert found.status_code == 403
    return found


def check_lost_for(scene: Scene, repository: int) -> bool:
    """Whether the readers of the mirror count a lost delivery of a commit's checks of the repository."""
    since = scene.watch.hub.clock() - timedelta(days=3)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        return losses.lost(connection, repository, losses.CHECK_EVENTS, since)


def test_a_delivery_first_seen_as_refused_for_its_owner_stays_a_loss_where_the_mirror_holds_the_repository(
    scene: Scene, reader: Queue
) -> None:
    """GitHub lists a check run that failed as refused `403` the first time the ledger sees it, for a repository the
    hub reads: the delivery is lost and is a loss at once, never open. Before #5099 the gap was closed `settled` with
    the reason `owner`, which the readers of losses leave out, so a lost failed check hid behind a newer pass of its
    name."""
    mirror_holds(scene, FOREIGN)
    lost = refused(scene, "check_run")
    assert json.loads(lost.delivery.body)["check_run"]["conclusion"] == "failure"
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 403, "expired")]
    assert check_lost_for(scene, FOREIGN)
    assert not check_lost_for(scene, OWN)
    assert proven(scene, FOREIGN)  # it was never open, so it holds no build as an open gap does
    health = scene.health()
    assert (health["open_failed"], health["import_reason"]) == (0, None)
    assert scene.reasons() == []
    assert ledger.STATS.opened == {(HOOK, "failed"): 1}
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}
    scene.later(DAY)
    assert (scene.source.redeliveries, scene.source.reads) == ([], [])  # nothing is asked for a closed gap
    assert reader.keys == []  # and no repository is read again for it


@pytest.mark.parametrize(
    ("event", "action"), [("check_suite", "requested"), ("check_suite", "rerequested"), ("workflow_job", "queued")]
)
def test_a_delivery_first_seen_as_refused_that_carries_no_result_is_no_loss(
    scene: Scene, event: str, action: str
) -> None:
    """A check suite GitHub asks an App to run carries no result (`store.ASKED`), and nothing of the hub reads a
    workflow job (`store.UNREAD`): refused for its owner it settles as before, also for a repository the hub reads."""
    mirror_holds(scene, FOREIGN)
    lost = refused(scene, event, action)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "owner", 403, "settled")]
    assert not check_lost_for(scene, FOREIGN)
    assert ledger.STATS.opened == {(HOOK, "owner"): 1}
    assert ledger.STATS.closed == {(HOOK, "settled"): 1}


def gap_actions(scene: Scene) -> list[tuple[Any, ...]]:
    """`(event, action, reason, closed_by)` of every gap."""
    return [
        tuple(row)
        for row in scene.watch.desk.rows("SELECT event, action, reason, closed_by FROM hub.gh_delivery_gap ORDER BY id")
    ]


def test_a_check_suite_first_seen_as_refused_that_completed_is_closed_as_a_loss(scene: Scene) -> None:
    """A check suite that completed carries a conclusion, which the hand-off of the pull requests reads: it is no
    request to an App, so its refusal settles nothing where the mirror holds the repository. No reader of losses asks
    for the event (`test_no_reader_of_losses_asks_for_an_event_the_ledger_settles_at_first_sight`), so it counts for
    none of them; the row says what was lost."""
    mirror_holds(scene, FOREIGN)
    lost = refused(scene, "check_suite", "completed")
    assert json.loads(lost.delivery.body)["check_suite"]["conclusion"] == "failure"
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 403, "expired")]
    assert gap_actions(scene) == [("check_suite", "completed", "failed", "expired")]
    assert not check_lost_for(scene, FOREIGN)
    assert proven(scene, FOREIGN)
    assert scene.health()["open_failed"] == 0


def test_a_check_suite_first_seen_as_refused_whose_action_the_list_does_not_name_is_closed_as_a_loss(
    scene: Scene,
) -> None:
    """Without its action nobody knows whether the suite carries a result: it exempts nothing."""
    mirror_holds(scene, FOREIGN)
    lost = refused(scene, "check_suite", "requested")
    lost.action = None
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 403, "expired")]


def test_a_refusal_first_seen_below_a_sweep_s_floor_counts_beyond_the_margin_by_the_reason_it_keeps(
    scene: Scene,
) -> None:
    """GitHub lists the refused check run later than a sweep reaches back, so only the sweep's last page holds it,
    below the floor: its gap is closed as a loss and counts as `beyond_margin` with the reason `failed`, never with
    the ledger's own word for it (`store.LOST`)."""
    mirror_holds(scene, FOREIGN)
    scene.push()
    scene.run()
    scene.watch.hub.clock.advance(1)
    late = refused(scene, "check_run", listed=False)
    _passes_with_traffic(scene, 990, 1000)
    assert scene.gaps() == []
    scene.hooks.publish(APP_ID)
    _passes_with_traffic(scene, ledger.SWEEP_SECONDS + ledger.PASS_SECONDS, 2000)
    assert scene.gaps() == [(late.delivery.delivery_id, "failed", 403, "expired")]
    assert ledger.STATS.beyond == {(HOOK, "failed"): 1}
    assert ledger.STATS.opened == {(HOOK, "failed"): 1}
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}
    assert check_lost_for(scene, FOREIGN)


def test_a_delivery_first_seen_as_refused_of_a_repository_the_mirror_does_not_hold_settles_as_before(
    scene: Scene,
) -> None:
    """The production case stays for the first sight too: the hub does not read that repository."""
    lost = refused(scene, "check_run")
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "owner", 403, "settled")]
    assert not check_lost_for(scene, FOREIGN)
    assert ledger.STATS.closed == {(HOOK, "settled"): 1}


def test_a_delivery_first_seen_as_refused_that_names_no_repository_is_a_loss_for_every_repository(
    scene: Scene,
) -> None:
    """GitHub's list names no repository for it, so nobody knows whose it is: as for a later refusal, it counts for
    every repository, but only for the readers of its own event."""
    lost = refused(scene, "check_run")
    lost.repository_id = None
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 403, "expired")]
    assert check_lost_for(scene, OWN)
    assert check_lost_for(scene, FOREIGN)
    assert not lost_for(scene, OWN)  # a reader of pushes does not count a check run


def test_no_reader_of_losses_asks_for_an_event_the_ledger_settles_at_first_sight() -> None:
    """`store.UNREAD` and the event of `store.ASKED` may name only events no reader of the mirror asks the ledger for.
    The reader of the workflow runs started outside asks for `workflow_run`, one of `losses.CHECK_EVENTS`."""
    asked = {*losses.CHECK_EVENTS, *mirrored.EVENTS, *sessionread.PULL_EVENTS, *cireports.EVENTS}
    assert "workflow_run" in asked
    assert not asked & {*store.UNREAD, store.SUITE}


def test_the_gaps_of_the_version_before_are_looked_for_only_until_none_is_left(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    before(scene)
    spend(scene, *(scene.push(drop=True, after=f"{index:040x}") for index in range(1, 3)))
    armed: list[int] = []
    original = askstore.arm_spent

    def seen(*args: Any, **values: Any) -> int:
        armed.append(original(*args, **values))
        return armed[-1]

    monkeypatch.setattr(askstore, "arm_spent", seen)
    monkeypatch.setattr(store, "BATCH", 1)
    scene.run()
    for _ in range(4):
        scene.later()
    assert armed == [1, 1, 0]  # a full batch asks for another look, the first one below it ends them
    assert {row[3] for row in scene.gaps()} == {"stored"}


def test_a_refusal_the_route_may_lift_keeps_the_gap_open(scene: Scene) -> None:
    """A later attempt refused for the secret (`401`) or not answered settles nothing."""
    lost = scene.push(drop=True)
    scene.redeliver = False
    scene.run()
    scene.hooks.redeliver(APP_ID, lost.id, sink=lambda *_: 401, now=scene.now())
    scene.hooks.redeliver(APP_ID, lost.id, sink=lambda *_: 500, now=scene.now())
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]


def test_a_gap_without_a_repository_holds_every_repository_and_one_with_it_only_its_own(
    scene: Scene, owner: psycopg.Connection[Any]
) -> None:
    scene.redeliver = False
    scene.push(drop=True)
    scene.run()
    assert not proven(scene, OWN)
    assert proven(scene, FOREIGN)
    owner.execute("UPDATE hub.gh_delivery_gap SET repository_id = NULL")  # the hub's writer may not
    assert not proven(scene, OWN)
    assert not proven(scene, FOREIGN)


# --- the content taken in ---


def test_the_content_is_read_after_the_last_ask_and_stored_through_the_route_s_checks(scene: Scene) -> None:
    """No redelivery ever arrives; `CONTENT_SECONDS` after the last ask the hub reads the delivery and stores it."""
    before(scene)
    lost = scene.push(drop=True)
    scene.watch.hub.clock.advance(1)
    scene.push(after="e" * 40)
    scene.source.redelivery_failure = "timeout"
    scene.run()
    for wait in redelivery.WAITS:
        scene.later(wait)
    assert len(scene.source.redeliveries) == askstore.MAX_ASKS
    assert due_at(scene, lost) == scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_SECONDS)
    scene.later(redelivery.CONTENT_SECONDS - 1)
    assert scene.source.reads == []
    assert not proven(scene, OWN)
    scene.later(1)
    assert scene.source.reads == [lost.id]
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "stored")
    assert proven(scene, OWN)
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1}
    [first, _, second] = scene.watch.desk.rows(
        "SELECT hook_id, delivery_id, event, owner, repository, headers, body, size, digest = sha256(body)"
        " FROM hub.github_delivery_raw ORDER BY seq"
    )
    assert first[0] == only_hook(scene)
    assert second[:5] == (only_hook(scene), lost.delivery.delivery_id, "push", "dfx-org", "dfx-org/agent")
    assert second[6:] == (lost.delivery.body, len(lost.delivery.body), True)
    assert "x-hub-signature-256" in first[5]
    assert "x-hub-signature-256" not in second[5]  # GitHub's answer proved it, no signature
    # counted `received` like a posted one, on the day of the read: the waits of the asks passed midnight
    [[received]] = scene.watch.desk.rows(
        "SELECT sum(count) FROM hub.github_delivery_count WHERE outcome = 'received' AND reason = 'push'"
    )
    assert received == 3
    scene.later(DAY)
    assert len(scene.source.reads) == 1


def test_a_signature_gap_is_read_too_once_its_asks_are_spent(scene: Scene) -> None:
    before(scene)
    refused = scene.push(secret=b"\x01" * 32)
    spend(scene, refused)
    scene.run()
    assert scene.gaps()[-1] == (refused.delivery.delivery_id, "signature", 401, "stored")
    assert scene.health()["open_signature"] == 0


def test_a_content_of_an_app_hook_needs_a_bound_installation(watch: Watch, stats: ledger.Stats) -> None:
    """Where an `app` hook's signature verified what GitHub lists, that hook speaks for the content; its installation is
    checked as the route checks it."""
    scene = Scene(watch, secret_of(create_app(admin(watch), APP_ID)))
    bind(watch, BOUND, app_id=APP_ID)

    def sent(number: int, *, drop: bool = False) -> Any:
        payload = app_push("Unhooked-Org", number)
        return scene.hooks.send(APP_ID, "push", payload, sink=scene.sink, now=scene.now(), drop=drop)

    assert sent(BOUND).status_code == 200
    watch.hub.clock.advance(1)
    lost = [sent(number, drop=True) for number in (BOUND, 999)]
    watch.hub.clock.advance(1)
    assert sent(BOUND).status_code == 200
    spend(scene, *lost, after=False)
    pool = watch.hub.app.state.hub.pool
    ledger.pass_hook(pool, scene.source, watch.hub.clock, redeliver=True, address=ADDRESS, kinds=True)
    closed = {row[0]: row[1:] for row in scene.gaps()}
    assert [closed[item.delivery.delivery_id] for item in lost] == [
        ("failed", 0, "stored"),
        ("owner", 0, "settled"),
    ]
    assert stats.contents == {(HOOK, contents.TAKEN): 1, (HOOK, contents.REFUSED): 1}
    assert counts(watch)[("refused", "installation")] == 1
    assert scene.health()["open_failed"] == 0
    assert scene.stored() == 3
    assert hook_of(scene, lost[0]) == only_hook(scene)


def test_an_owner_hook_that_signs_the_app_s_webhook_judges_every_owner_s_content(scene: Scene) -> None:
    """The shape of production, without an `app` hook: what the hook's own owner lost is stored, what another owner's
    repository sent is refused as the route refuses it."""
    before(scene)
    own, others = scene.push(drop=True), foreign(scene)
    spend(scene, own, others)
    scene.run()
    assert {row[0]: row[1:] for row in scene.gaps()} == {
        own.delivery.delivery_id: ("failed", 0, "stored"),
        others.delivery.delivery_id: ("owner", 502, "settled"),
    }
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1, (HOOK, contents.REFUSED): 1}
    assert hook_of(scene, own) == only_hook(scene)
    assert scene.stored() == 3


# --- the hook that speaks for the content ---


def other_push(secret: bytes, delivery_id: str | None = None) -> gh.Delivery:
    """A valid delivery of `Other-Org`, signed with the `secret` of its own hook."""
    payload = gh.push(repo("Other-Org"), "refs/heads/main", "0" * 40, SHA, 1000)
    return gh.deliver("push", payload, secret, delivery_id=delivery_id)


def test_a_foreign_hook_that_names_the_app_s_webhook_never_judges_the_content(scene: Scene) -> None:
    """The holder of another owner's secret posts valid deliveries of their own owner with the `X-GitHub-Hook-ID` of the
    App's webhook, which no signature covers, newer than everything else the hub holds. GitHub's list names none of
    them, so the lost delivery is judged by the App webhook's hook."""
    lost, own = lost_one(scene), only_hook(scene)
    other = secret_of(create(admin(scene.watch), "Other-Org"))
    for _ in range(5):
        named = other_push(other)
        assert named.headers["X-GitHub-Hook-ID"] == lost.delivery.headers["X-GitHub-Hook-ID"]
        assert scene.sink("", named.headers, named.body) == 200
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1}
    assert hook_of(scene, lost) == own


def test_a_foreign_row_under_an_id_of_github_s_list_proves_no_hook(scene: Scene) -> None:
    """Even where another hook's holder knew an ID before GitHub's try came through, that try is answered `409`, and
    only a delivery GitHub lists accepted proves a hook."""
    lost, own = lost_one(scene), only_hook(scene)
    known = scene.push(drop=True, after="c" * 40)
    named = other_push(secret_of(create(admin(scene.watch), "Other-Org")), known.delivery.delivery_id)
    assert scene.sink("", named.headers, named.body) == 200
    answered: list[int] = []

    def sink(url: str, headers: Any, body: bytes) -> int:
        answered.append(scene.sink(url, headers, body))
        return answered[-1]

    scene.hooks.redeliver(APP_ID, known.id, sink=sink, now=scene.now())
    assert answered == [409]
    scene.run()
    assert hook_of(scene, known) != own
    assert {run.hook_id for run in signed(scene)} == {own}
    assert hook_of(scene, lost) == own


def signed(scene: Scene) -> list[signing.Run]:
    """Which hook signed the App's webhook when, as the ledger keeps it on the hook's row."""
    [[found]] = scene.watch.desk.rows("SELECT signing FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    return signing.loaded(found)


def rotated(scene: Scene) -> UUID:
    """The App's webhook is signed with the hook of `Other-Org` from now on, and the hook of before stays active; the
    new hook."""
    old = {row[0] for row in scene.watch.desk.rows("SELECT id FROM hub.github_hook")}
    scene.hooks.configure(APP_ID, ADDRESS, secret_of(create(admin(scene.watch), "Other-Org")))
    [new] = {row[0] for row in scene.watch.desk.rows("SELECT id FROM hub.github_hook")} - old
    return UUID(str(new))


def others(scene: Scene) -> Any:
    """A delivery of `Other-Org` the hub accepts through the hook of `rotated`, a second after what came before it."""
    scene.watch.hub.clock.advance(1)
    payload = gh.push(repo("Other-Org"), "refs/heads/main", "0" * 40, "d" * 40, 1000)
    came = scene.hooks.send(APP_ID, "push", payload, sink=scene.sink, now=scene.now())
    assert came is not None
    assert came.status_code == 200
    scene.watch.hub.clock.advance(1)
    return came


def judged_by_nobody(scene: Scene, lost: Any, found: UUID, reader: Queue) -> None:
    """The gap of `lost` stays open and holds its repository, no request leaves for its content however often it is due,
    and its repository `found` is read once; after GitHub's three days it counts as lost."""
    scene.run()
    for passes in range(2, 4):
        scene.later(redelivery.CONTENT_AGAIN_SECONDS)
        assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): passes}
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, None)]
    assert scene.source.reads == []
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_redelivery_budget")[0][0] == 0
    assert reader.keys == [(queue.Key.repo(found), "reconcile")]
    assert proven(scene, OWN)
    assert not proven(scene, FOREIGN)
    scene.later(ledger.WINDOW_SECONDS)
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "expired")]
    assert scene.source.reads == []


def test_after_a_rotation_a_delivery_of_the_new_hook_s_owner_is_not_judged_by_the_old_hook(
    scene: Scene, reader: Queue
) -> None:
    """Nothing was accepted since the webhook moved to another active hook, so the hub knows only the hook of before. It
    would refuse the delivery of the new hook's owner for good and hide the loss; the gap stays open instead."""
    found = listed(scene, FOREIGN)
    before(scene)
    rotated(scene)
    lost = foreign(scene)
    spend(scene, lost, after=False)
    judged_by_nobody(scene, lost, found, reader)


def test_a_delivery_between_two_hooks_is_judged_by_neither(scene: Scene, reader: Queue) -> None:
    """The hook of before accepted one before the lost delivery and the new hook one after it: which of them signed the
    lost one is not known."""
    found, old = listed(scene, FOREIGN), only_hook(scene)
    before(scene)
    new = rotated(scene)
    lost = foreign(scene)
    others(scene)
    spend(scene, lost, after=False)
    assert [run.hook_id for run in signed(scene)] == [old, new]
    judged_by_nobody(scene, lost, found, reader)


def test_between_two_deliveries_of_the_new_hook_the_new_hook_judges(scene: Scene, reader: Queue) -> None:
    listed(scene, FOREIGN)
    before(scene)
    new = rotated(scene)
    others(scene)
    lost = foreign(scene)
    others(scene)
    spend(scene, lost, after=False)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "stored")]
    assert hook_of(scene, lost) == new
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1}
    assert reader.keys == []


@pytest.mark.parametrize(("seconds", "kept"), [(-1, 1), (1, 0)])
def test_a_delivery_that_came_long_after_its_accepted_attempt_proves_no_hook(
    scene: Scene, seconds: int, kept: int
) -> None:
    """Another receiver answered GitHub's try `2XX`; the hub got the delivery by a later one, maybe another secret."""
    payload = gh.push(repo(), "refs/heads/main", "0" * 40, SHA, 1000)
    late = scene.hooks.send(APP_ID, "push", payload, sink=lambda *_: 200, now=scene.now())
    scene.watch.hub.clock.advance(ledger.ARRIVAL_SECONDS + seconds)
    assert scene.arrive(late) == 200
    scene.run()
    assert len(signed(scene)) == kept
    assert accepted_at(scene) is not None


def test_a_content_taken_in_proves_no_hook(scene: Scene) -> None:
    """Its row has no signature, so a later try another receiver accepted says nothing of a hook or of its secret."""
    lost = lost_one(scene)
    scene.run()
    assert hook_of(scene, lost) == only_hook(scene)
    known, accepted = signed(scene), accepted_at(scene)
    assert [run.hook_id for run in known] == [only_hook(scene)]
    scene.hooks.redeliver(APP_ID, lost.id, sink=lambda *_: 200, now=scene.now())
    scene.later()
    assert (signed(scene), accepted_at(scene)) == (known, accepted)
    with scene.watch.hub.app.state.hub.pool.connection() as connection:
        assert store.stored_of(connection, [lost.delivery.delivery_id, "unknown"]) == {lost.delivery.delivery_id: None}


def test_the_delivery_is_stored_after_the_gap_s_own_writes(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store takes the lock every post to the route waits for, so nothing of the gap is written behind it."""
    lost_one(scene)
    seen: list[tuple[Any, ...]] = []
    original = intake.keep

    def keep(connection: Any, checked: intake.Checked, now: Any) -> int | str | None:
        seen.extend(
            connection.execute(
                "SELECT g.closed_by, h.open_failed FROM hub.gh_delivery_gap g JOIN hub.gh_hook_health h USING (hook)"
            ).fetchall()
        )
        return original(connection, checked, now)

    monkeypatch.setattr(intake, "keep", keep)
    scene.run()
    assert [tuple(row) for row in seen] == [("stored", 0)]
    assert scene.stored() == 3


# --- the content refused, held or of another delivery ---


def _header(found: dict[str, Any], name: str, value: str) -> dict[str, Any]:
    request = found["request"]
    return {**found, "request": {**request, "headers": {**request["headers"], name: value}}}


def _padded(found: dict[str, Any]) -> dict[str, Any]:
    request = found["request"]
    return {**found, "request": {**request, "payload": {**request["payload"], "padding": "x" * (1024 * 1024)}}}


@pytest.mark.parametrize(
    ("change", "reason", "counted"),
    [
        (_padded, "size", "size"),
        (lambda found: _header(found, "X-GitHub-Event", "No Event!"), "request", "headers"),
        (lambda found: _header(found, "Content-Type", "text/plain"), "request", "headers"),
    ],
)
def test_a_content_the_route_would_refuse_settles_the_gap(
    scene: Scene, change: Any, reason: str, counted: str, reader: Queue
) -> None:
    listed(scene)
    lost = lost_one(scene)
    scene.source.content_change = change
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, reason, 0, "settled")
    assert scene.health()["open_failed"] == 0
    assert scene.stored() == 2
    assert counts(scene.watch)[("refused", counted)] == 1
    assert ledger.STATS.contents == {(HOOK, contents.REFUSED): 1}
    assert reader.keys == []


def test_a_delivery_that_arrives_during_the_read_is_not_stored_twice(scene: Scene) -> None:
    """The replay guard of the route holds for the content as well."""
    lost = lost_one(scene)
    scene.source.on_content = lambda: scene.arrive(lost)
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "stored")
    assert scene.stored() == 3
    assert ledger.STATS.contents == {(HOOK, contents.HELD): 1}
    assert counts(scene.watch)[("refused", "replay")] == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda answer: {**answer, "guid": "another-delivery"},
        lambda answer: _header(answer, "X-GitHub-Delivery", "another-delivery"),
        lambda answer: _header(answer, "X-GitHub-Event", "pull_request"),
    ],
    ids=["guid", "delivery", "event"],
)
def test_a_content_of_another_delivery_or_event_is_never_taken_in(scene: Scene, reader: Queue, change: Any) -> None:
    found = listed(scene)
    lost = lost_one(scene)
    scene.source.content_change = change
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "expired")
    assert scene.stored() == 2
    assert ledger.STATS.contents == {(HOOK, contents.MISMATCH): 1}
    assert reader.keys == [(queue.Key.repo(found), "reconcile")]


def test_of_a_gap_whose_event_github_did_not_name_only_the_delivery_is_compared(
    scene: Scene, owner: psycopg.Connection[Any]
) -> None:
    lost = lost_one(scene)
    owner.execute("UPDATE hub.gh_delivery_gap SET event = NULL")  # the hub's writer may not
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "stored")


# --- no content ---


def answers(scene: Scene, answer: int | str) -> None:
    """GitHub answers every read of a content with the status `answer`, with a text, with more than the client takes,
    or without the part `answer` of the request."""
    if isinstance(answer, int):
        scene.source.content_status = answer
    elif answer == "large":
        scene.source.content_failure = "invalid_answer"
    elif answer == "text":
        scene.source.content_change = lambda _: "no delivery"
    else:
        scene.source.content_change = lambda told: {**told, "request": {**told["request"], answer: None}}


@pytest.mark.parametrize("answer", [404, 410, "payload"])
def test_without_a_content_the_repository_is_read_once_and_the_gap_expires(
    scene: Scene, reader: Queue, answer: int | str
) -> None:
    """The gap closes `expired`, which still counts as lost for a merge (`mirrored.LOST`, `ghmirror.losses`)."""
    found = listed(scene)
    listed(scene, FOREIGN)
    lost = lost_one(scene)
    answers(scene, answer)
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "expired")
    assert reader.keys == [(queue.Key.repo(found), "reconcile")]
    assert ledger.STATS.contents == {(HOOK, contents.GONE): 1}
    assert ledger.STATS.closed == {(HOOK, "expired"): 1}
    for _ in range(3):
        scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    assert len(scene.source.reads) == len(reader.keys) == 1


@pytest.mark.parametrize("apart", [False, True], ids=["in the hub", "in the mirror process"])
def test_the_hub_reads_the_repository_once_wherever_the_ledger_s_job_runs(
    scene: Scene, owner: psycopg.Connection[Any], reader: Queue, apart: bool
) -> None:
    """ADR-4716 section 4. Red before: the mirror process queued the read in its own memory, from which nobody takes,
    and noted the gap as read. As the hub's stand-in the job queues it directly and sends no message."""
    once = [(queue.Key.repo(listed(scene)), "reconcile")]
    lost_one(scene)
    answers(scene, 404)
    owner.execute(f"LISTEN {duty.CHANNEL}")
    context = scene.watch.hub.app.state.hub
    mirror = Link(context, duty.MIRROR)
    if apart:
        mirror.attach()
    try:
        scene.run()
    finally:
        if apart:
            mirror.detach()
    assert reader.keys == ([] if apart else once)
    told = [note.payload for note in owner.notifies(timeout=1)]
    asked = [text for text in told if json.loads(text)["k"] == "read"]
    assert len(asked) == int(apart)
    for text in asked:
        Link(context, duty.HUB).take(text)
    assert reader.keys == once


def test_a_read_that_could_not_be_asked_for_is_asked_for_again(scene: Scene) -> None:
    """The gap nobody may judge comes due every hour: until the hub was told, each time asks, and none after it."""
    found = listed(scene)
    lost_one(scene)
    scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = created_at")
    asked: list[UUID] = []

    def told(repo_id: UUID) -> bool:
        asked.append(repo_id)
        return len(asked) > 1

    queue.relay(told)
    try:
        scene.run()
        assert (asked, contents.READ) == ([found], {})
        for _ in range(3):
            scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    finally:
        queue.relay(None)
    assert (asked, len(contents.READ)) == ([found, found], 1)


@pytest.mark.parametrize("answer", [400, 422, "headers", "text", "large"])
def test_an_answer_that_cannot_be_read_gives_nothing_up_and_is_asked_again(
    scene: Scene, reader: Queue, answer: int | str
) -> None:
    """Only GitHub's clear word that it has the delivery no more closes the gap `expired`."""
    listed(scene)
    lost = lost_one(scene)
    answers(scene, answer)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert reader.keys == []
    assert ledger.STATS.contents == {(HOOK, "no_answer"): 1}
    assert due_at(scene, lost) == scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_AGAIN_SECONDS)
    scene.source.content_status = scene.source.content_failure = scene.source.content_change = None
    scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]


def test_an_attempt_github_cannot_send_again_has_its_repository_read_once(scene: Scene, reader: Queue) -> None:
    found = listed(scene)
    scene.push(drop=True)
    scene.hooks.refuse = 404
    scene.run()
    assert scene.gaps()[0][3] == "expired"
    assert reader.keys == [(queue.Key.repo(found), "reconcile")]


def test_a_gap_without_a_repository_leaves_it_to_the_regular_reconciliation(
    scene: Scene, owner: psycopg.Connection[Any], reader: Queue
) -> None:
    listed(scene)
    lost_one(scene)
    owner.execute("UPDATE hub.gh_delivery_gap SET repository_id = NULL")  # the hub's writer may not
    scene.source.content_status = 404
    scene.run()
    assert scene.gaps()[-1][3] == "expired"
    assert reader.keys == []


def test_a_proof_that_comes_later_still_lets_the_content_be_read(scene: Scene) -> None:
    """GitHub lists the accepted delivery before the lost ones only later. Until then nothing is read or counted against
    a bound, and each gap is looked at once an hour."""
    scene.push(after="b" * 40, listed=False)
    scene.watch.hub.clock.advance(1)
    lost = [scene.push(drop=True, after=f"{index:040x}") for index in range(1, 3)]
    spend(scene, *lost)
    due = scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_AGAIN_SECONDS)
    scene.run()
    scene.later()
    assert {row[3] for row in scene.gaps()} == {None}
    assert {due_at(scene, item) for item in lost} == {due}
    assert scene.source.reads == []
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_redelivery_budget")[0][0] == 0
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 2}
    scene.hooks.publish(APP_ID)
    scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 2, (HOOK, contents.TAKEN): 2}


@pytest.mark.parametrize("bound", [1, redelivery.UNPROVEN])
def test_gaps_no_hook_speaks_for_hold_up_no_redelivery(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, bound: int
) -> None:
    monkeypatch.setattr(redelivery, "UNPROVEN", bound)
    spend(scene, *(scene.push(drop=True, after=f"{index:040x}") for index in range(1, 6)), after=False)
    later = scene.push(drop=True, after="c" * 40)
    scene.run()
    assert scene.source.reads == []
    assert scene.source.redeliveries == [later.id]
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): min(5, 2 * bound)}  # before each of two looks


def accepted_at(scene: Scene) -> Any:
    """The newest accepted delivery on the hook's row, which every hub process reads and moves."""
    [[found]] = scene.watch.desk.rows("SELECT accepted_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    return found


def test_a_retired_hook_speaks_for_no_content(scene: Scene) -> None:
    lost = lost_one(scene)
    scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = created_at")
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 1}
    assert scene.source.reads == []
    assert due_at(scene, lost) == scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_AGAIN_SECONDS)
    scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = NULL")
    scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    assert {row[3] for row in scene.gaps()} == {"stored"}


def test_a_hook_retired_while_the_read_is_out_leaves_the_gap_open(scene: Scene) -> None:
    lost = lost_one(scene)
    scene.source.on_content = lambda: scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = created_at")
    scene.run()
    assert scene.source.reads == [lost.id]
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 1}
    assert due_at(scene, lost) == scene.watch.hub.clock() + timedelta(seconds=redelivery.CONTENT_AGAIN_SECONDS)


# --- the bounds ---


def _lost(scene: Scene, count: int) -> list[Any]:
    before(scene)
    found = [scene.push(drop=True, after=f"{index:040x}") for index in range(1, count + 1)]
    spend(scene, *found)
    return found


def test_the_reads_share_the_bounds_of_the_asks(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """`PER_PASS` and the identity's hour (`gh_redelivery_budget`) hold asks and reads together."""
    monkeypatch.setattr(redelivery, "PER_HOUR", 5)
    _lost(scene, 4)
    scene.push(drop=True, after="c" * 40)
    scene.push(drop=True, after="d" * 40)
    scene.run()
    assert len(scene.source.reads) + len(scene.source.redeliveries) == redelivery.PER_PASS
    scene.later()
    scene.later()
    assert len(scene.source.reads) + len(scene.source.redeliveries) == 5
    assert sum(row[0] for row in scene.watch.desk.rows("SELECT this_hour FROM hub.gh_redelivery_budget")) == 5


def test_an_answer_of_the_hook_holds_the_hook_and_ends_the_pass(scene: Scene) -> None:
    lost = _lost(scene, 2)
    scene.source.content_status = 403
    scene.source.answer_headers = {"retry-after": "600"}
    scene.run()
    assert len(scene.source.reads) == 1
    [[hold, holds]] = scene.watch.desk.rows("SELECT ask_hold_until, ask_holds FROM hub.gh_hook_health")
    assert (hold, holds) == (datetime.fromtimestamp(scene.now() + 600, UTC), 1)  # the double's clock has whole seconds
    assert ledger.STATS.contents == {(HOOK, "rate_limited"): 1}
    scene.later()
    assert len(scene.source.reads) == 1
    scene.source.content_status = None
    scene.later(600)
    assert len(scene.source.reads) == 2
    scene.later(redelivery.CONTENT_AGAIN_SECONDS)
    assert {row[3] for row in scene.gaps()} == {"stored"}
    [[holds]] = scene.watch.desk.rows("SELECT ask_holds FROM hub.gh_hook_health")
    assert holds == 0
    assert len(lost) == 2


@pytest.mark.parametrize(
    ("code", "outcome", "reads", "wait"),
    [("timeout", "no_answer", 2, redelivery.CONTENT_AGAIN_SECONDS), ("provider_busy", "not_sent", 1, 0)],
)
def test_a_read_without_an_answer_is_due_again(scene: Scene, code: str, outcome: str, reads: int, wait: int) -> None:
    """One that may have reached GitHub is due again later and lets the pass go on; one that did not leave is taken back
    as an ask is: due again at once, counted in the identity's hour, and the pass ends."""
    lost = _lost(scene, 2)
    scene.source.content_failure = code
    scene.run()
    assert len(scene.source.reads) == reads
    assert ledger.STATS.contents == {(HOOK, outcome): reads}
    assert scene.health()["open_failed"] == len(lost)
    assert {due_at(scene, item) for item in lost} == {scene.watch.hub.clock() + timedelta(seconds=wait)}
    assert scene.watch.desk.rows("SELECT this_hour FROM hub.gh_redelivery_budget")[0][0] == reads
    scene.source.content_failure = None
    scene.later(max(wait, ledger.PASS_SECONDS))
    assert {row[3] for row in scene.gaps()} == {"stored"}


def test_no_read_leaves_after_the_pass_s_deadline(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    lost = lost_one(scene)
    monkeypatch.setattr(redelivery, "_ended", lambda run, until: "deadline")
    scene.run()
    assert scene.source.reads == []
    assert ledger.STATS.contents == {(HOOK, "not_sent"): 1}
    assert due_at(scene, lost) == scene.watch.hub.clock()  # taken back: the next pass may read it
    assert scene.gaps()[-1][3] is None


def test_the_switch_of_the_redelivery_off_reads_nothing(scene: Scene) -> None:
    lost_one(scene)
    scene.redeliver = False
    scene.run()
    assert scene.source.reads == []


def test_the_textfile_shows_the_reads_from_zero(scene: Scene) -> None:
    lost_one(scene)
    pool = scene.watch.hub.app.state.hub.pool
    with pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    for outcome in redelivery.CONTENT_OUTCOMES:
        assert f'agent_hub_github_delivery_contents_total{{hook="{HOOK}",outcome="{outcome}"}} 0' in lines
    scene.run()
    with pool.connection() as connection:
        lines = ledger.lines(connection, scene.watch.hub.clock(), frozenset({HOOK}))
    assert f'agent_hub_github_delivery_contents_total{{hook="{HOOK}",outcome="taken"}} 1' in lines


# --- which hook signed when ---

A, B = UUID(int=1), UUID(int=2)
START = datetime(2026, 12, 31, 10, tzinfo=UTC)


def at(second: int) -> datetime:
    return START + timedelta(seconds=second)


def told(runs: list[signing.Run]) -> list[tuple[str, int, int]]:
    """Each run as its hook and the seconds of its first and last delivery."""
    names = {A: "A", B: "B"}
    return [(names[run.hook_id], (run.first - START).seconds, (run.last - START).seconds) for run in runs]


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        ([(A, 1), (A, 5), (A, 3)], [("A", 1, 5)]),
        ([(A, 1), (A, 5), (B, 3)], [("A", 1, 1), ("B", 3, 3), ("A", 5, 5)]),
        ([(A, 1), (B, 3), (B, 6), (A, 9)], [("A", 1, 1), ("B", 3, 6), ("A", 9, 9)]),
        ([(A, 1), (A, 5), (B, 5), (A, 9)], [("A", 1, 1), ("A", 5, 5), ("B", 5, 5), ("A", 9, 9)]),
        ([(B, 1), (B, 5), (A, 5), (B, 9)], [("B", 1, 1), ("A", 5, 5), ("B", 5, 5), ("B", 9, 9)]),
    ],
    ids=["one", "between", "two", "same-second", "same-second-first"],
)
def test_the_runs_of_a_hook_end_where_another_hook_verified_one(
    points: list[tuple[UUID, int]], expected: list[tuple[str, int, int]]
) -> None:
    """In one walk or in several, in any order and noted again: the same runs."""
    noted = [(at(second), hook) for hook, second in points]
    whole = signing.merged([], noted, after=at(0))
    assert told(whole) == expected
    single: list[signing.Run] = []
    for point in noted:
        single = signing.merged(single, [point], after=at(0))
    assert told(signing.merged(single, noted, after=at(0))) == expected
    assert signing.merged(whole, noted, after=at(0)) == whole
    assert signing.loaded(signing.dumped(whole)) == whole


def test_a_hook_speaks_only_between_two_deliveries_it_verified() -> None:
    runs = [signing.Run(A, at(1), at(5)), signing.Run(B, at(7), at(9))]
    assert [signing.speaker(runs, at(second)) for second in range(11)] == [
        *(None, None, A, A, A, None),
        *(None, None, B, None, None),
    ]
    assert signing.speaker(runs, None) is None


def test_only_the_newest_runs_within_the_window_are_kept() -> None:
    points = [(at(second), A if second % 2 else B) for second in range(1, 2 * signing.MAX_RUNS)]
    kept = signing.merged([], points, after=at(0))
    assert (len(kept), kept[-1].last) == (signing.MAX_RUNS, points[-1][0])
    assert signing.merged(kept, [], after=points[-2][0]) == kept[-1:]
    assert signing.merged([signing.Run(A, at(1), at(9))], [], after=at(5)) == [signing.Run(A, at(1), at(9))]


def test_the_body_of_a_payload_is_utf_8_and_never_fails() -> None:
    assert contents.body_of({"a": ["ü", 1]}) == '{"a":["ü",1]}'.encode()
    lone = contents.body_of({"a": "\ud800"})
    assert json.loads(lone) == {"a": "\ud800"}


def test_the_content_of_an_answer() -> None:
    answer = {"guid": "g", "request": {"headers": {"X-GitHub-Event": "push", "X-Odd": 1}, "payload": {"a": 1}}}
    assert listing.content_of(json.dumps(answer).encode()) == listing.Content("g", {"x-github-event": "push"}, {"a": 1})
    assert listing.content_of(b'{"guid": "g", "request": {"headers": null, "payload": null}}') is None
    odd = [{**answer, "guid": 5}, {"guid": "g", "request": {"headers": {}, "payload": "text"}}]
    for body in (b"{no json", b"[]", b"{}", b"[" * 100_000, *(json.dumps(item).encode() for item in odd)):
        with pytest.raises(listing.Failed, match="invalid_answer"):
            listing.content_of(body)
