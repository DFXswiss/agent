"""U-RUN-contexts (contracts/changes/PR-LINK-CREATOR.md, "Every pair of versions"): the creator's row and link of a pull
request another task's session adopted first, in both orders, for every hub and runner version: the registration ends
`done`, so the device reports the outcomes, or the update to this version brings it there."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner import store as runner_store
from agent_runner.contexts import involvement, prlinks, store
from agent_runner.contexts.env import ContextEnv
from agent_runner.sync.http import HubRefusal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from .kit import ckit
from .test_wiring import succeeded_pull

MIGRATION = Path(runner_store.__file__).parent / "migrations" / "20270102023000_creation_links_again.sql"
HUBS = {"H0": None, "H1": (409, "id_conflict"), "H2": (404, "not_found")}
"""What each hub version answers the creator's link while it does not have the creator's row: H0 linked no adoption yet,
so the link is free; the two later ones gave it to the adopter."""


def behind(ck: Any, hub: str) -> None:
    """The hub of the kit answers a link as the version `hub`: with the creator's row the link is the creator's."""
    took: Callable[[Any], Any] = ck.store._link

    def answer(body: Any) -> tuple[int, dict[str, Any]]:
        refusal = HUBS[hub]
        if refusal is not None and not ck.store.involved:
            return refusal[0], {"error": refusal[1]}
        status, found = took(body)
        return status, found

    ck.store._link = answer


def as_version(monkeypatch: pytest.MonkeyPatch, runner: str) -> None:
    """The runner decides as the version `runner`: R0 keeps a refusal for good, R1 sends a refused link again after the
    row was taken, and neither takes a `409` from before the row for anything but final."""
    if runner == "R2":
        return

    async def never(_conn: Any, _operation_id: str) -> bool:
        return False

    async def refused_only(conn: Any, operation_id: str) -> bool:
        cursor = await conn.execute(
            "UPDATE runner.context_pr_link SET state = 'pending', next_at = NULL WHERE operation_id = %s"
            " AND state = 'refused'",
            (operation_id,),
        )
        return bool(cursor.rowcount)

    monkeypatch.setattr(store, "involvement_open", never)
    monkeypatch.setattr(store, "link_again", never if runner == "R0" else refused_only)


async def state(env: Any, operation_id: str) -> str:
    async with env.pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT state || CASE WHEN tag IS NULL THEN '' ELSE ', named' END FROM runner.context_pr_link"
            " WHERE operation_id = %s",
            (operation_id,),
        )
        row = await cursor.fetchone()
    assert row is not None
    return str(row[0])


async def later(env: Any, contexts: ContextEnv) -> int:
    """A round of the links after every backoff ended."""
    async with env.pool.connection() as conn:
        await conn.execute("UPDATE runner.context_pr_link SET next_at = NULL")
    return await prlinks.round(contexts)


async def updated(env: Any) -> None:
    """The runner was updated to this version: its migration ran."""
    async with env.pool.connection() as conn:
        await conn.execute(MIGRATION.read_text(encoding="utf-8"))


@pytest.mark.parametrize("order", ["row first", "link first"])
@pytest.mark.parametrize("runner", ["R0", "R1", "R2"])
@pytest.mark.parametrize("hub", list(HUBS))
def test_every_pair_of_versions_registers_the_creator_s_link(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, hub: str, runner: str, order: str
) -> None:
    """One pair loses the link: a hub that refuses it for good and a runner that believes it. That registration is
    repaired when both are updated."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env)
        behind(ck, hub)
        with monkeypatch.context() as patched:
            as_version(patched, runner)
            if order == "row first":
                assert await involvement.round(ck.contexts) == 1
                assert await prlinks.round(ck.contexts) == 1
            else:
                assert await prlinks.round(ck.contexts) == 1
                if hub != "H0":
                    assert await state(env, op_id) == ("refused" if (hub, runner) in LOST_FIRST else "pending")
                assert await involvement.round(ck.contexts) == 1
                if hub != "H0" and runner == "R2":
                    assert await prlinks.round(ck.contexts) == 1  # with the row, before any backoff ends
                await later(env, ck.contexts)
            lost = (hub, runner, order) == ("H1", "R0", "link first")
            assert await state(env, op_id) == ("refused" if lost else "done, named")
            assert await later(env, ck.contexts) == 0
        if lost:
            behind(ck, "H2")
            await updated(env)
            assert await prlinks.round(ck.contexts) == 1
            assert await state(env, op_id) == "done, named"
        assert len(ck.store.stored) == 1

    run(rig, body)


LOST_FIRST = {("H1", "R0"), ("H1", "R1")}
"""The pairs whose runner keeps the first answer to an early link as a refusal."""


@pytest.mark.parametrize("runner", ["R1", "R2"])
def test_a_conflict_answered_before_the_row_and_stored_after_it_is_not_final(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, runner: str
) -> None:
    """Both requests are on their way at once to a hub that still answers `409`: it refuses the link, takes the row, and
    the device stores the row's answer first. Nothing sends the refusal again then, so this version does not store it as
    one; what the version before stored goes out once more with the update."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env)
        send = prlinks.send

        async def crossing(contexts: ContextEnv, _target: str, _sent: dict[str, object]) -> None:
            monkeypatch.setattr(prlinks, "send", send)
            assert await involvement.round(contexts) == 1
            raise HubRefusal(409, "id_conflict")

        with monkeypatch.context() as patched:
            as_version(patched, runner)
            monkeypatch.setattr(prlinks, "send", crossing)
            assert await prlinks.round(ck.contexts) == 1
            assert await state(env, op_id) == ("pending" if runner == "R2" else "refused")
            if runner == "R1":
                assert await later(env, ck.contexts) == 0
        if runner == "R1":
            await updated(env)
        assert await later(env, ck.contexts) == 1
        assert await state(env, op_id) == "done, named"

    run(rig, body)


def test_a_conflict_after_the_hub_has_the_row_is_final(rig: Rig) -> None:
    """The hub gave the session no link with its row and refuses it afterwards: the link is another creator's or a
    person's, and nothing asks again."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env)
        assert await involvement.round(ck.contexts) == 1
        ck.store.refuse["link"] = (409, "id_conflict")
        assert await prlinks.round(ck.contexts) == 1
        assert await state(env, op_id) == "refused"
        assert await later(env, ck.contexts) == 0

    run(rig, body)


def test_the_update_sends_only_the_refused_links_of_creations_the_hub_knows(rig: Rig) -> None:
    """An adoption's refused link, one of a creation whose row the hub refused, and a registered one stay as they
    are."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        known = await succeeded_pull(env, 1, number=1)
        rowless = await succeeded_pull(env, 2, number=2)
        adopted = await succeeded_pull(env, 3, number=3, existing=True)
        linked = await succeeded_pull(env, 4, number=4)
        async with env.pool.connection() as conn:
            for op_id, link, row in (
                (known, "refused", "done"),
                (rowless, "refused", "refused"),
                (adopted, "refused", "done"),
                (linked, "done", "done"),
            ):
                await store.pr_link_state(conn, op_id, link)
                await store.involvement_state(conn, op_id, row)
        await updated(env)
        assert [await state(env, op_id) for op_id in (known, rowless, adopted, linked)] == [
            "pending",
            "refused",
            "refused",
            "done",
        ]
        assert await prlinks.round(ck.contexts) == 1
        assert await state(env, known) == "done, named"

    run(rig, body)
