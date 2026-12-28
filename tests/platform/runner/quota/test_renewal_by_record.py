"""U-RUN-quota (ADR-1882, "Built: every subscription of a person takes a use"; `quota.renewal`, step 8): a renewal that
waits for its write belongs to its record. Once the owner chose whom a subscription serves, the hub finds the record by
its ID alone, and the row, the only copy of the rotated refresh token, is written by that ID. One rule for both
programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_runner.credentials import program_records, subscriptions
from agent_runner.quota import program_renewal, renewal
from agent_runner.quota.renewal import RETRY_S

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE
from ..credentials.subscription_kit import PROGRAM_KIND
from .test_login_refusals import refuse_one_write
from .test_passing_renewal_failures import NOW, PRIMARY, Provider, Scene, login_of, run

TABLES = {PRIMARY: renewal.TABLE, PROGRAM_KIND: program_renewal.TABLE}
"""The table of the renewals by record ID of a scene's program."""
EITHER_PROGRAM = pytest.mark.parametrize("kind", list(TABLES), ids=["first", "second"])
USE = {"pool": False, "orgs": [ORG_A]}


def end_mark(scene: Scene, *, taken: bool = False) -> None:
    """The owner chose whom the subscription serves: the same record at its next version, no primary one any more
    (`taken`: another login is the primary one since)."""
    hub, kind = scene.hub, scene.record_kind
    body = {**login_of(scene.kind, "0"), "use": USE}
    hub.add(body, owner=ALICE, kind=kind, version=2, record_id=scene.id)
    del scene.env.hub.records[(ALICE, kind)]
    if taken:
        hub.add(login_of(scene.kind, "other"), owner=ALICE, kind=kind, primary=True, version=2)


async def waiting(scene: Scene) -> tuple[int, int]:
    """How many renewals wait under their owner, and how many under their record's ID."""
    [(by_owner,)] = await scene.env.rows("SELECT count(*) FROM runner.credential_renewal")
    [(by_id,)] = await scene.env.rows(f"SELECT count(*) FROM runner.{TABLES[scene.kind]}")
    return by_owner, by_id


async def renewed_but_not_written(scene: Scene, provider: Provider) -> None:
    """The provider replaced the login, and the hub did not take the write."""
    scene.api = scene.hub.state_api = program_records.PERSONAL_API  # a hub that ends a mark lists by this level
    refuse_one_write(scene)
    await scene.tick(NOW)
    assert (provider.asked, await waiting(scene)) == (1, (1, 0))


def assert_written(scene: Scene, provider: Provider) -> None:
    stored = scene.hub.opened(scene.id)
    assert (stored["token"], stored["refresh_token"], stored["use"]) == ("access-1", "refresh-1", USE)
    assert scene.hub.served[scene.id].record["header"]["version"] == 3
    assert not scene.hub.served[scene.id].primary
    assert provider.asked == 1


@EITHER_PROGRAM
@pytest.mark.parametrize("taken", [False, True], ids=["no-primary", "another-primary"])
def test_a_renewal_that_arrives_after_the_mark_ended_is_written_by_the_record_s_id(
    store_dsn: str, kind: str, *, taken: bool
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        end_mark(scene, taken=taken)
        await scene.tick(NOW + RETRY_S)
        assert_written(scene, provider)
        assert await waiting(scene) == (0, 0)
        assert f"runner.renewal pending_by_id id={scene.id}" in scene.env.log()

    run(store_dsn, kind, ALICE, body)


@EITHER_PROGRAM
def test_a_moved_renewal_that_is_refused_again_waits_under_its_id(store_dsn: str, kind: str) -> None:
    """The row moved and the write by ID failed: nothing is lost, and the walk of the renewals by ID writes it."""

    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        end_mark(scene)
        scene.hub.put_refusals.append((503, {"error": "unavailable"}))
        await scene.tick(NOW + RETRY_S)
        assert (provider.asked, await waiting(scene)) == (1, (0, 1))
        scene.start()
        await (scene.further.tick if kind == PRIMARY else scene.renewing.tick)(desired(scene), NOW + 2 * RETRY_S)
        assert_written(scene, provider)
        assert await waiting(scene) == (0, 0)

    run(store_dsn, kind, ALICE, body)


def desired(scene: Scene) -> dict[str, Any]:
    return {"quota_poll_owners": [ALICE], "subscriptions": {"api": scene.api, "primary_renewal": True}}


def test_the_walk_by_id_never_renews_a_login_whose_renewal_waits_under_the_owner(store_dsn: str) -> None:
    """The first program's further records have a poller of their own, which may read the record before the row moved.
    It holds the refresh token the row replaced, so another request would end the login at the provider."""

    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        end_mark(scene)
        for after in range(0, 120, 30):
            await scene.further.tick(desired(scene), NOW + RETRY_S + after)
        assert_written(scene, provider)
        assert await waiting(scene) == (0, 0)

    run(store_dsn, PRIMARY, ALICE, body)


@EITHER_PROGRAM
@pytest.mark.parametrize("read", ["marked", "unread"])
def test_a_renewal_stays_under_its_owner_until_the_list_says_the_mark_ended(
    store_dsn: str, kind: str, read: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        if read == "unread":
            end_mark(scene)
            scene.hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        else:
            scene.env.hub.put_refusals.append((403, {"error": "forbidden"}))
        await scene.tick(NOW + RETRY_S)
        assert (provider.asked, await waiting(scene)) == (1, (1, 0))
        assert "pending_by_id" not in scene.env.log()

    run(store_dsn, kind, ALICE, body)


@EITHER_PROGRAM
def test_a_row_moves_once_and_replaces_none(store_dsn: str, kind: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        table = TABLES[kind]
        columns = "owner_id, base_version, base_record, record, created_at"
        copied = f"INSERT INTO runner.credential_renewal (kind, {columns}) SELECT %s, {columns} FROM runner.{table}"
        before = await scene.env.rows(f"SELECT {columns} FROM runner.credential_renewal")
        assert await renewal.refile(scene.env.context, table, ALICE, scene.id)
        assert await scene.env.rows(f"SELECT {columns} FROM runner.{table}") == before
        assert await waiting(scene) == (0, 1)
        assert not await renewal.refile(scene.env.context, table, ALICE, scene.id)  # none left to move
        await scene.env.rows(f"{copied} RETURNING kind", scene.record_kind)
        assert not await renewal.refile(scene.env.context, table, ALICE, scene.id)  # one stands there already
        assert await waiting(scene) == (1, 1)

    run(store_dsn, kind, ALICE, body)


def test_a_row_by_id_of_a_primary_record_is_kept(store_dsn: str) -> None:
    """The hub refuses a write by ID for the primary record, so the row is neither written nor dropped."""

    async def body(scene: Scene, provider: Provider) -> None:
        await renewed_but_not_written(scene, provider)
        assert await renewal.refile(scene.env.context, renewal.TABLE, ALICE, scene.id)
        scene.store_login(login_of(PRIMARY, "0"), 2)
        [row] = await renewal.pending(scene.env.context)
        assert not await renewal.flush(scene.env.context, row)
        assert await waiting(scene) == (0, 1)
        assert "reason=refused code=primary" in scene.env.log()

    run(store_dsn, PRIMARY, ALICE, body)


def drop(scene: Scene) -> None:
    del scene.hub.served[scene.id]


@pytest.mark.parametrize(
    ("happens", "marked", "expected"),
    [
        (lambda _scene: None, True, subscriptions.STORED),
        (end_mark, True, subscriptions.UNMARKED),
        (end_mark, False, subscriptions.STORED),
        (drop, True, None),
    ],
    ids=["primary", "mark-ended", "by-id", "removed"],
)
@EITHER_PROGRAM
def test_the_list_says_whether_the_record_still_is_the_primary_one(
    store_dsn: str, kind: str, happens: Callable[[Scene], None], *, marked: bool, expected: str | None
) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        happens(scene)
        context, stored = scene.env.context, scene.record_kind
        assert await subscriptions.held_at_hub(context, ALICE, scene.id, stored, marked=marked) == expected

    run(store_dsn, kind, ALICE, body)
