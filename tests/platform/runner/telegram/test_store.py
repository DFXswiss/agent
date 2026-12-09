"""U-RUN-telegram store (ADR-706): the writes of `telegram.store` that change the offset and drop the rows of the former
updates are one transaction - a failure in between never leaves the offset at its new value with the former rows kept
(an update of the new bot or numbering with a former ID would be taken for the former one)."""

from __future__ import annotations

import psycopg
import pytest

from agent_runner.telegram import bridge, store

from ..credentials.kit import ALICE
from .support import BOT_ID, Rig, run

OTHER_BOT = BOT_ID + 1
RECORD = "0193000c-0000-7000-8000-0000000000f1"
REFUSE = (
    "CREATE FUNCTION public.telegram_test_refuse() RETURNS trigger LANGUAGE plpgsql AS"
    " $$BEGIN RAISE EXCEPTION 'refused by the test'; END$$;"
    " CREATE TRIGGER telegram_test_refuse BEFORE DELETE ON runner.telegram_update"
    " FOR EACH STATEMENT EXECUTE FUNCTION public.telegram_test_refuse()"
)
ALLOW = "DROP TRIGGER telegram_test_refuse ON runner.telegram_update; DROP FUNCTION public.telegram_test_refuse()"


def test_another_bot_and_a_renumbering_change_the_offset_and_the_rows_together(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]
        await rig.served()
        async with rig.env.pool.connection() as conn:
            await store.confirm(conn, ALICE, 500)
            await store.mark(conn, ALICE, 499, store.HELD)
            await conn.execute(REFUSE)
            before = await store.poll(conn, ALICE)
            assert before is not None
            assert (before.bot_id, before.update_offset) == (BOT_ID, 500)
            # the DELETE fails: the UPDATE of the same call is undone with it
            with pytest.raises(psycopg.errors.RaiseException):
                await store.set_record(conn, ALICE, 7, OTHER_BOT, RECORD)
            with pytest.raises(psycopg.errors.RaiseException):
                await store.renumbered(conn, ALICE, 3)
            assert await store.poll(conn, ALICE) == before
            assert await store.update(conn, ALICE, 499) is not None
            await conn.execute(ALLOW)
            await store.renumbered(conn, ALICE, 3)
            after = await store.poll(conn, ALICE)
            assert after is not None
            assert after.update_offset == 3
            assert await store.update(conn, ALICE, 499) is None
            await store.mark(conn, ALICE, 4, store.HELD)
            await store.set_record(conn, ALICE, 7, OTHER_BOT, RECORD)
            moved = await store.poll(conn, ALICE)
            assert moved is not None
            assert (moved.bot_id, moved.update_offset, moved.record_id) == (OTHER_BOT, 0, RECORD)
            assert await store.update(conn, ALICE, 4) is None

    run(store_dsn, monkeypatch, body)


def test_an_answer_of_telegram_never_replaces_a_stopped_state(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`recovered` (the poller after a `getUpdates` Telegram answered) sets `ok` after a conflict or an unreachable
    Telegram, never over a `token_revoked` or `mismatch` another path set meanwhile, and never for another record."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]
        await rig.served()
        async with rig.env.pool.connection() as conn:
            found = await store.poll(conn, ALICE)
            assert found is not None
            assert found.record_version is not None
            assert found.record_id is not None
            record = (found.record_version, found.record_id)
            for before, after in (
                ("conflict", "ok"),
                ("unreachable", "ok"),
                ("token_revoked", "token_revoked"),
                ("mismatch", "mismatch"),
            ):
                await store.set_state(conn, ALICE, before)
                await store.recovered(conn, ALICE, record)
                now = await store.poll(conn, ALICE)
                assert now is not None
                assert now.state == after, before
            await store.set_state(conn, ALICE, "unreachable")
            await store.recovered(conn, ALICE, (record[0] + 1, record[1]))  # another version: not this row's record
            now = await store.poll(conn, ALICE)
            assert now is not None
            assert now.state == "unreachable"

    run(store_dsn, monkeypatch, body)
