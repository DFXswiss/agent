"""U-RUN-central (the address of the archive channel; rule E-62, ADR-538 section 4b point 3, step P4): a central
executor reports its setting `ARCHIVE_URL` in the outbox item `central_channel` to a hub of `central.api` 3, once per
URL and daemon start; a runner device, an installation without the setting and an older hub get no item. The item is
written to the real store and held against its contract."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agent_guest.schema import SchemaSet
from agent_runner.central import channel
from agent_runner.central.reconcile import STEPS
from agent_runner.sync.outbox import open_item

from ..credentials.kit import kit_env
from .kit import DEVICE, OTHER, Env, central, reverify, world_with_other

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
URL = "https://archive.example/archive/v1"
NEWER = "https://archive-2.example/archive/v1"
Json = dict[str, Any]


def run(dsn: str, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, world=world_with_other()) as env:
            reverify(env)
            await body(env)

    asyncio.run(main())


def api3(env: Env, *executors: str, level: object = 3) -> Json:
    """The desired state of a hub whose section `central` has the level `level` and names `executors`."""
    return central(env, *executors, functions=("operations",), api=level)


async def items(env: Env) -> list[Json]:
    rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    return [open_item(env.sync.storage_key, seq, kind, bytes(blob)) for seq, kind, blob in rows if kind == channel.KIND]


def lines(env: Env) -> list[str]:
    return [line for line in env.log().splitlines() if line.startswith("runner.central")]


def test_a_central_executor_reports_its_archive_channel_once_per_url(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        context = env.context
        context.config.archive_url = URL
        desired = api3(env, DEVICE)
        assert await channel.report(context, desired) is True
        assert await channel.report(context, desired) is False  # the same URL again: nothing
        [item] = await items(env)
        assert item == {"url": URL, "at": item["at"]}
        assert SCHEMAS.errors("outbox/objects.json#/$defs/body_central_channel", item) == []
        assert lines(env) == ["runner.central channel_reported"]
        # a new setting is reported once
        context.config.archive_url = NEWER
        assert await channel.report(context, desired) is True
        assert [found["url"] for found in await items(env)] == [URL, NEWER]
        # a new daemon reports again
        delattr(context, channel.ATTRIBUTE)
        assert await channel.report(context, desired) is True
        assert len(await items(env)) == 3

    run(store_dsn, body)


def test_nothing_is_reported_without_the_setting_the_role_or_the_hub(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        context = env.context
        assert await channel.report(context, api3(env, DEVICE)) is False  # no setting
        context.config.archive_url = URL
        for desired in (
            None,
            api3(env, DEVICE, level=2),  # an older hub does not know the item
            api3(env, DEVICE, level=True),
            api3(env, DEVICE, level="3"),
            api3(env, OTHER),  # a runner device: no certificate names it
        ):
            assert await channel.report(context, desired) is False
        assert channel.takes(api3(env, DEVICE, level=4)) is True
        assert await items(env) == []
        assert lines(env) == []

    run(store_dsn, body)


def test_the_reconcile_step_reports_the_channel(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        context = env.context
        _minted, step, _builds, _images, _device_builds, _operations = STEPS
        assert (step.order, step.name) == (73, "central_channel")
        context.config.archive_url = URL
        await step.run(type("Run", (), {"context": context, "desired": None})())
        assert await items(env) == []
        await step.run(type("Run", (), {"context": context, "desired": api3(env, DEVICE)})())
        assert [found["url"] for found in await items(env)] == [URL]

    run(store_dsn, body)
