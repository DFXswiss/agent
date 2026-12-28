"""U-RUN-quota (ADR-1027 section 2, 05-runner.md section 10.6; `quota.unopened`): the elected device says which record
it repeatedly cannot open, so the hub can elect one that opens it. The same for every login of either agent program: its
key may still arrive (`AFTER_S`), a record that stays closed is named once an hour, and a new version, a record that
opens and an older hub end it. A record the device refuses while it fetches it is never cached; it counts the same."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.crypto.ids import uuid7
from agent_runner.quota import unopened
from agent_runner.quota.subscription import SubscriptionPoller
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from tests.platform.contracts.harness import Contracts

from ..credentials.kit import ALICE, make_record
from ..credentials.subscription_kit import PROGRAM_KIND
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, PRIMARY, Provider, Scene, login_of, run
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
    asyncio.run(unopened.failed(context, None, owner="o", record_id="r", version=1, now=NOW + 6000))
    unopened.opened(context, "r", 1)  # the older version this device still caches says nothing about the newer one
    assert unopened._failing(context)["r"].version == version
    unopened.opened(context, "r", version)
    assert unopened._failing(context) == {}


def refuse(scene: Scene, reason: str) -> None:
    """The hub's record of the scene is one this device refuses."""
    record = scene.hub.served[scene.id].record
    if reason == "signature_invalid":
        record["sig"] = make_record({"token": "other"})["sig"]
    else:
        record["header"] = {**record["header"], "author": uuid7()}


@EVERY_LOGIN
@pytest.mark.parametrize("reason", ["signature_invalid", "wrap_unauthorized"])
@pytest.mark.parametrize("held", [False, True], ids=["never-cached", "older-one-cached"])
def test_a_record_refused_while_it_is_fetched_is_named_as_one_that_stays_closed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, *, reason: str, held: bool
) -> None:
    async def refreshed(_poller: SubscriptionPoller) -> bool:
        return True

    monkeypatch.setattr(SubscriptionPoller, "_refresh_logs", refreshed)

    async def body(scene: Scene, provider: Provider) -> None:
        context = scene.env.context
        provider.refused = set()
        scene.claims = True
        if held:
            await scene.notice()
        elif scene.primary:
            await cache.purge(context, owner, scene.record_kind)
        scene.store_login(login_of(kind, "0"), 2)
        refuse(scene, reason)
        with contextlib.suppress(cache.RecordRefused):
            await scene.notice()
        await rounds(scene, NOW, NOW + unopened.AFTER_S)
        assert await reported(scene) == []
        end = NOW + unopened.AFTER_S + 1200
        await rounds(scene, NOW + unopened.AFTER_S, end)
        [item] = await reported(scene)
        assert (item["owner_id"], item["subscription_id"], item["unopened"]) == (owner, scene.id, 2)
        assert f"code={reason}" in scene.env.log()
        assert set(provider.reads) <= ({"access-0"} if held else set())
        # a new version that verifies: fetched with the next round, read, and nothing is reported any more
        scene.store_login(login_of(kind, "new"), 3)
        await rounds(scene, end, end + 2 * unopened.AGAIN_S)
        assert provider.reads[-1] == "access-new"
        assert len(await reported(scene)) == 1
        assert (cache.refused(context), unopened._failing(context)) == ({}, {})

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_refused_record_of_an_owner_the_hub_names_another_device_for_is_not_counted(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        scene.claims, scene.named = True, False
        scene.store_login(login_of(kind, "0"), 2)
        refuse(scene, "signature_invalid")
        for at in (NOW, NOW + 1000):
            with pytest.raises(cache.RecordRefused):
                await scene.notice()
            await scene.tick(at)
        assert (await reported(scene), unopened._failing(scene.env.context)) == ([], {})

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND])
def test_a_cached_login_is_read_while_the_logs_are_not_reached(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The newer version was refused; the older one, which opens here, is read whether the newer one can be judged again
    or not."""

    async def not_reached(_poller: SubscriptionPoller) -> bool:
        return False

    monkeypatch.setattr(SubscriptionPoller, "_refresh_logs", not_reached)

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        await scene.notice()
        scene.store_login(login_of(kind, "1"), 2)
        refuse(scene, "signature_invalid")
        with pytest.raises(cache.RecordRefused):
            await scene.notice()
        await scene.tick(NOW)
        assert provider.reads == ["access-0"]

    run(store_dsn, kind, ALICE, body)


@pytest.mark.parametrize("kind", cache.KINDS)
def test_only_a_refused_subscription_login_is_counted(kind: str) -> None:
    context = type("Context", (), {})()
    cache.refused(context)[ALICE, kind] = cache.Refusal(ALICE, "r", 2)
    asyncio.run(unopened.refused(context, None, {ALICE}, NOW))
    assert ("r" in unopened._failing(context)) is (kind in SUBSCRIPTION_KINDS)


@pytest.mark.parametrize(
    ("record", "code"),
    [
        (None, "header_invalid"),
        ({"header": {"id": "x"}}, "header_invalid"),
        (make_record({"token": "t"}, owner=uuid7()), "header_invalid"),  # the record of somebody else
        (make_record({"token": "t"}), "version_conflict"),  # older than the cached one, which opens
    ],
)
def test_a_record_that_names_no_failure_of_this_device_is_not_kept(record: object, code: str) -> None:
    context = type("Context", (), {})()
    cache.note_refused(context, ALICE, ALICE, "github", record, code=code)
    assert cache.refused(context) == {}
