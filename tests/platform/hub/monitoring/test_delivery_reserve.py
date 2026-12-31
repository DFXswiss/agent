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
from agent_hub.automerge import mirrored
from agent_hub.deliveryledger import askstore, contents, ledger, listing, redelivery, store
from agent_hub.pulls import queue
from agent_hub.webhooks import intake
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_delivery_ledger import ADDRESS, APP_ID, HOOK, SHA, Scene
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
    """The process's counts and what it knows of the gaps of the version before and of the hook that speaks for the
    App's webhook, fresh for each test."""
    monkeypatch.setattr(redelivery, "ARMED", set())
    monkeypatch.setattr(redelivery, "PROVEN", {})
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


def spend(scene: Scene, *lost: Any) -> None:
    """The gaps of `lost` as the version before the read of the content left them: every ask made long ago, due for
    nothing."""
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
    """An own delivery that never came, its asks spent, beside one the hub stored through its webhook before."""
    scene.push(after="b" * 40)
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
    """The gaps open at the release: every ask spent, refused `403` each time, and no walk reaches back to those
    attempts any more. The read of the content closes them."""
    scene.push()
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
    assert scene.stored() == 1


def test_the_gaps_of_the_version_before_are_looked_for_only_until_none_is_left(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.push(after="b" * 40)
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
    scene.push(after="b" * 40)
    lost = scene.push(drop=True)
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
    [first, second] = scene.watch.desk.rows(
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
    assert received == 2
    scene.later(DAY)
    assert len(scene.source.reads) == 1


def test_a_signature_gap_is_read_too_once_its_asks_are_spent(scene: Scene) -> None:
    scene.push(after="b" * 40)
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
    came = scene.hooks.send(APP_ID, "push", app_push("Unhooked-Org", BOUND), sink=scene.sink, now=scene.now())
    assert came is not None
    assert came.status_code == 200
    lost = [
        scene.hooks.send(APP_ID, "push", app_push(owner, number), sink=scene.sink, now=scene.now(), drop=True)
        for owner, number in (("Unhooked-Org", BOUND), ("Unhooked-Org", 999))
    ]
    spend(scene, *lost)
    pool = watch.hub.app.state.hub.pool
    ledger.pass_hook(pool, scene.source, watch.hub.clock, redeliver=True, address=ADDRESS, kinds=True)
    closed = {row[0]: row[1:] for row in scene.gaps()}
    assert [closed[item.delivery.delivery_id] for item in lost if item is not None] == [
        ("failed", 0, "stored"),
        ("owner", 0, "settled"),
    ]
    assert stats.contents == {(HOOK, contents.TAKEN): 1, (HOOK, contents.REFUSED): 1}
    assert counts(watch)[("refused", "installation")] == 1
    assert scene.health()["open_failed"] == 0
    assert scene.stored() == 2
    assert hook_of(scene, lost[0]) == only_hook(scene)


def test_an_owner_hook_that_signs_the_app_s_webhook_judges_every_owner_s_content(scene: Scene) -> None:
    """The shape of production, without an `app` hook: what the hook's own owner lost is stored, what another owner's
    repository sent is refused as the route refuses it."""
    scene.push(after="b" * 40)
    own, others = scene.push(drop=True), foreign(scene)
    spend(scene, own, others)
    scene.run()
    assert {row[0]: row[1:] for row in scene.gaps()} == {
        own.delivery.delivery_id: ("failed", 0, "stored"),
        others.delivery.delivery_id: ("owner", 502, "settled"),
    }
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1, (HOOK, contents.REFUSED): 1}
    assert hook_of(scene, own) == only_hook(scene)
    assert scene.stored() == 2


# --- the hook that speaks for the content ---


def other_push(secret: bytes, delivery_id: str | None = None) -> gh.Delivery:
    """A valid delivery of `Other-Org`, signed with the `secret` of its own hook."""
    payload = gh.push(repo("Other-Org"), "refs/heads/main", "0" * 40, SHA, 1000)
    return gh.deliver("push", payload, secret, delivery_id=delivery_id)


def test_a_foreign_hook_that_names_the_app_s_webhook_never_judges_the_content(scene: Scene) -> None:
    """The holder of another owner's secret posts valid deliveries of their own owner with the `X-GitHub-Hook-ID` of the
    App's webhook, which no signature covers, newer than everything else the hub holds. GitHub's list names none of
    them, so the lost delivery is judged by the App webhook's hook, also in the first pass after a restart."""
    lost, own = lost_one(scene), only_hook(scene)
    redelivery.PROVEN.clear()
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
    redelivery.PROVEN.clear()
    scene.run()
    assert hook_of(scene, known) != own
    assert redelivery.PROVEN[HOOK][1] == own
    assert hook_of(scene, lost) == own


def test_after_a_rotation_the_newest_accepted_delivery_names_the_hook(scene: Scene) -> None:
    lost, before = lost_one(scene), only_hook(scene)
    scene.hooks.configure(APP_ID, ADDRESS, secret_of(create(admin(scene.watch), "DFX-Org")))
    came = scene.push(after="c" * 40)
    assert came.status_code == 200
    scene.run()
    assert hook_of(scene, lost) == hook_of(scene, came) != before


def test_a_content_taken_in_proves_no_hook(scene: Scene) -> None:
    """Its row has no signature, so a later try another receiver accepted says nothing of a hook or of its secret."""
    lost = lost_one(scene)
    scene.run()
    assert hook_of(scene, lost) == only_hook(scene)
    known, accepted = redelivery.PROVEN[HOOK], accepted_at(scene)
    scene.hooks.redeliver(APP_ID, lost.id, sink=lambda *_: 200, now=scene.now())
    scene.later()
    assert (redelivery.PROVEN[HOOK], accepted_at(scene)) == (known, accepted)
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
    assert scene.stored() == 2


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
    assert scene.stored() == 1
    assert counts(scene.watch)[("refused", counted)] == 1
    assert ledger.STATS.contents == {(HOOK, contents.REFUSED): 1}
    assert reader.keys == []


def test_a_delivery_that_arrives_during_the_read_is_not_stored_twice(scene: Scene) -> None:
    """The replay guard of the route holds for the content as well."""
    lost = lost_one(scene)
    scene.source.on_content = lambda: scene.arrive(lost)
    scene.run()
    assert scene.gaps()[-1] == (lost.delivery.delivery_id, "failed", 0, "stored")
    assert scene.stored() == 2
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
    assert scene.stored() == 1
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


def test_without_a_proven_hook_the_gap_stays_open_until_a_delivery_proves_one(scene: Scene) -> None:
    """GitHub lists nothing the hub accepted yet, so no hook speaks for the content, though the hub has one: nothing is
    read or counted against a bound, and each gap is counted once a pass."""
    lost = [scene.push(drop=True, after=f"{index:040x}") for index in range(1, 3)]
    spend(scene, *lost)
    due = scene.watch.hub.clock()
    scene.run()
    scene.later()
    assert redelivery.PROVEN == {}
    assert {row[3] for row in scene.gaps()} == {None}
    assert {due_at(scene, item) for item in lost} == {due}
    assert scene.source.reads == []
    assert scene.watch.desk.rows("SELECT count(*) FROM hub.gh_redelivery_budget")[0][0] == 0
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 4}
    scene.push(after="b" * 40)
    scene.later()
    assert {row[3] for row in scene.gaps()} == {"stored"}
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 4, (HOOK, contents.TAKEN): 2}


def test_a_gap_no_hook_speaks_for_holds_up_no_redelivery(scene: Scene) -> None:
    spend(scene, scene.push(drop=True))
    later = scene.push(drop=True, after="c" * 40)
    scene.run()
    assert scene.source.reads == []
    assert scene.source.redeliveries == [later.id]


def accepted_at(scene: Scene) -> Any:
    """The newest accepted delivery on the hook's row, which every hub process reads and moves."""
    [[found]] = scene.watch.desk.rows("SELECT accepted_at FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    return found


def shared(scene: Scene, seconds: float) -> None:
    """Another process moved the hook's row: its newest accepted delivery is `seconds` after this process's proof."""
    at = redelivery.PROVEN[HOOK][0] + timedelta(seconds=seconds)
    scene.watch.desk.execute("UPDATE hub.gh_hook_health SET accepted_at = %s WHERE hook = %s", at, HOOK)


def test_a_process_that_missed_the_newest_accepted_delivery_judges_nothing(scene: Scene) -> None:
    """The App's webhook is signed with another hook since, which only the other hub process saw. This one would refuse
    a delivery of the new hook's owner for good with the old hook; it leaves the gap open until it meets the hook."""
    scene.push(after="b" * 40)
    lost = foreign(scene)
    spend(scene, lost)
    shared(scene, 1)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, None)]
    assert scene.source.reads == []
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 1}
    scene.hooks.configure(APP_ID, ADDRESS, secret_of(create(admin(scene.watch), "Other-Org")))
    payload = gh.push(repo("Other-Org"), "refs/heads/main", "0" * 40, "d" * 40, 1000)
    came = scene.hooks.send(APP_ID, "push", payload, sink=scene.sink, now=scene.now())
    assert came is not None
    assert came.status_code == 200
    scene.later()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 502, "stored")]
    assert hook_of(scene, lost) == hook_of(scene, came)


@pytest.mark.parametrize("seconds", [0, -60])
def test_a_process_that_met_the_newest_accepted_delivery_judges(scene: Scene, seconds: int) -> None:
    lost = lost_one(scene)
    shared(scene, seconds)
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, "stored")]
    assert ledger.STATS.contents == {(HOOK, contents.TAKEN): 1}


def test_a_retired_hook_speaks_for_no_content(scene: Scene) -> None:
    lost = lost_one(scene)
    scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = created_at")
    scene.run()
    assert scene.gaps() == [(lost.delivery.delivery_id, "failed", 0, None)]
    assert ledger.STATS.contents == {(HOOK, contents.NO_HOOK): 1}
    assert scene.source.reads == []
    assert due_at(scene, lost) == scene.watch.hub.clock()
    scene.watch.desk.execute("UPDATE hub.github_hook SET retired_at = NULL")
    scene.later()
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
    scene.push(after="b" * 40)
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
