"""U-RUN-quota (ADR-1892 section 6d; `quota.reading`): every item names the time of its own read and, towards a hub that
takes it, the very record the device read, for every login of both programs, a person's and an organization's. Before,
every item of a round named the start of the round, so a login stored after that start and read in the same round looked
older than its record. In the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from agent_runner.credentials import subscriptions
from agent_runner.quota import reading, renewal
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text

from ..credentials.kit import ALICE
from ..credentials.subscription_kit import KIND
from .test_login_refusals import refuse_one_write
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, PRIMARY, Provider, Scene, login_of, run
from .test_program_quota import quota_items


async def tick(scene: Scene, at: float, *, copies: bool = True) -> None:
    """One round towards a hub that takes failures and, with `copies`, the record that was read."""
    section: dict[str, Any] = {"api": scene.api, "primary_renewal": True, "outcomes": True}
    desired = {"quota_poll_owners": [scene.owner], "subscriptions": section | ({"read_copies": True} if copies else {})}
    if scene.kind == PRIMARY:
        await scene.first.tick(desired, at)
    elif scene.kind == KIND:
        await scene.further.tick(desired, at)
    else:
        await scene.renewing.tick(desired, at)
        await scene.program.tick(desired, at)


def passing(scene: Scene) -> list[float]:
    """The device's wall clock, set by hand."""
    wall = [NOW]
    scene.env.sync.wall = lambda: wall[0]
    return wall


async def readings(scene: Scene) -> list[dict[str, Any]]:
    return [item for item in await quota_items(scene.env) if "windows" in item]


def dead(provider: Provider) -> None:
    """Refused without a mark of the record, so the round itself reports the need."""
    provider.broken = httpx.Response(401, json={"error": "refresh_token_reused"})


def works(provider: Provider) -> None:
    provider.refused.clear()
    provider.down, provider.broken = False, None


def down(provider: Provider) -> None:
    provider.down = True


ANSWERS = pytest.mark.parametrize("answer", [works, dead, down], ids=["windows", "refused", "failure"])


@EVERY_LOGIN
@ANSWERS
def test_an_item_names_the_record_that_was_read_only_towards_a_hub_that_takes_it(
    store_dsn: str, kind: str, owner: str, answer: Callable[[Provider], None]
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        answer(provider)
        await tick(scene, NOW, copies=False)
        before = await quota_items(scene.env)
        assert before
        assert all("read_copy" not in item for item in before)
        await tick(scene, NOW + POLL_S)
        items = (await quota_items(scene.env))[len(before) :]
        read = {"id": scene.id, "sig": scene.hub.served[scene.id].record["sig"]}
        assert items
        assert [item.get("read_copy") for item in items] == [read] * len(items)
        # stored again under the same ID and version: the copy tells the two apart
        works(provider)
        scene.store_login(login_of(kind, "again"), 1)
        again = {"id": scene.id, "sig": scene.hub.served[scene.id].record["sig"]}
        assert again != read
        await scene.notice()
        await tick(scene, NOW + 2 * POLL_S)
        assert (await readings(scene))[-1]["read_copy"] == again
        await scene.env.sync.pusher.drain()  # the items pass the contract at the hub

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_record_read_late_in_a_round_names_the_time_of_its_own_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        works(provider)
        wall = passing(scene)

        def slow() -> None:
            wall[0] += 40

        if kind == PRIMARY:  # the one own login of an owner: what comes before its read in the round takes the time
            looks = scene.first.eligible

            async def eligible(desired: Mapping[str, Any] | None, now: float) -> list[tuple[str, int]]:
                slow()
                return await looks(desired, now)

            monkeypatch.setattr(scene.first, "eligible", eligible)
        else:  # another record of the owner is read first
            provider.reading = slow
            scene.hub.add(login_of(kind, "2"), owner=owner, kind=scene.record_kind)
            assert await subscriptions.sync_owner(scene.env.context, owner, scene.record_kind)
        await tick(scene, NOW)
        times = sorted(item["fetched_at"] for item in await readings(scene))
        assert times == ([time_text(NOW + 40)] if kind == PRIMARY else [time_text(NOW), time_text(NOW + 40)])

    run(store_dsn, kind, owner, body)


def test_the_time_of_a_reading_is_measured_from_the_begin_of_its_round(store_dsn: str) -> None:
    async def body(scene: Scene, _provider: Provider) -> None:
        context, wall = scene.env.context, passing(scene)
        assert reading.at(context, NOW) == NOW  # no round began
        reading.begin_round(context, NOW)
        wall[0] += 5
        assert (reading.at(context, NOW), reading.current(context, NOW)) == (NOW, NOW + 5)
        reading.begin(context)
        wall[0] += 5
        assert (reading.at(context, NOW), reading.current(context, NOW)) == (NOW + 5, NOW + 10)
        assert reading.at(context, NOW + 1) == NOW + 1  # of another round
        wall[0] = NOW - 60  # the clock was set back: never before the round
        reading.begin(context)
        assert reading.at(context, NOW) == NOW

    run(store_dsn, PRIMARY, ALICE, body)


def test_a_renewal_kept_by_id_stays_while_its_record_is_the_primary_one(store_dsn: str) -> None:
    """The hub takes no write by ID for the primary record, and the row is the only copy of the new refresh token: it is
    neither written nor dropped, as for the second program."""

    async def body(scene: Scene, provider: Provider) -> None:
        context = scene.env.context
        refuse_one_write(scene)
        await scene.tick(NOW)
        assert provider.asked == 1
        row = await renewal.pending_primary(context, ALICE)
        assert row is not None
        moved = await renewal._further(context, row)
        scene.store_login(login_of(PRIMARY, "0"), 2)
        assert not await renewal.flush(context, moved)
        assert [kept.id for kept in await renewal.pending(context)] == [scene.id]
        assert "reason=refused code=primary" in scene.env.log()

    run(store_dsn, PRIMARY, ALICE, body)
