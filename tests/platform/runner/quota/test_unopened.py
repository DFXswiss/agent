"""U-RUN-quota (ADR-1027 section 2, 05-runner.md section 10.6; `quota.unopened`): the elected device says which record
it repeatedly cannot open, so the hub can elect one that opens it. The same for every login of either agent program: its
key may still arrive (`AFTER_S`), a record that stays closed is named once an hour, and a new version, a record that
opens and an older hub end it."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.quota import unopened
from tests.platform.contracts.harness import Contracts

from .test_passing_renewal_failures import EVERY_LOGIN, NOW, Provider, Scene, login_of, run
from .test_program_quota import quota_items

STEP = 60


async def reported(scene: Scene) -> list[dict[str, Any]]:
    return [item for item in await quota_items(scene.env) if "unopened" in item]


async def rounds(scene: Scene, start: float, end: float) -> None:
    for at in range(int(start), int(end), STEP):
        await scene.tick(float(at))


@EVERY_LOGIN
def test_a_record_that_stays_closed_is_named_with_its_version_once_an_hour(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.claims = True
        scene.store_login(login_of(kind, "0"), 2, epoch=2)  # sealed for a key this device does not have
        await scene.notice()
        await rounds(scene, NOW, NOW + unopened.AFTER_S)
        assert await reported(scene) == []  # the key of a new version may only arrive with the next synchronisation
        end = NOW + unopened.AFTER_S + 1200  # the longest time between two tries of a poller is 900 s
        await rounds(scene, NOW + unopened.AFTER_S, end)
        [item] = await reported(scene)
        assert (item["owner_id"], item["subscription_id"], item["unopened"]) == (owner, scene.id, 2)
        assert set(item) == {"owner_id", "subscription_id", "unopened", "fetched_at"}
        Contracts.load().validate("outbox/item.json", {"origin_seq": 1, "item_kind": "quota", "body": item})
        await rounds(scene, end, end + unopened.AGAIN_S + 900)
        assert [found["unopened"] for found in await reported(scene)] == [2, 2]
        assert provider.reads == []
        # a new version that opens: read at once, and nothing is reported any more
        scene.store_login(login_of(kind, "new"), 3)
        await scene.notice()
        later = end + unopened.AGAIN_S + 960
        await rounds(scene, later, later + 2 * unopened.AGAIN_S)
        assert provider.reads[0] == "access-new"
        assert len(await reported(scene)) == 2

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_an_older_hub_gets_no_report(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        scene.store_login(login_of(kind, "0"), 2, epoch=2)
        await scene.notice()
        await rounds(scene, NOW, NOW + 3000)
        assert await reported(scene) == []

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("version", [2, 3])
def test_the_first_failure_counts_per_version(version: int) -> None:
    """A device the duty comes back to says at its first try that the same version still does not open; another version
    gets its time again."""

    class Context:
        pass

    context = Context()
    unopened._failing(context)["r"] = unopened.Failing(2, NOW)

    async def failed() -> float:
        await unopened.failed(context, None, owner="o", record_id="r", version=version, now=NOW + 5000)
        return unopened._failing(context)["r"].since

    assert asyncio.run(failed()) == (NOW if version == 2 else NOW + 5000)
    unopened.opened(context, "r")
    assert unopened._failing(context) == {}
