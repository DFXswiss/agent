"""U-RUN-monitor seal and parts (ADR-940 sections 2 and 5): a monitor's sealed parts under the workgroup key, the
digests, and the parts read from the hub."""

from __future__ import annotations

import pytest

from agent_guest import monitor as guest
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.monitor import parts, seal
from agent_runner.sync.http import HubRefusal

from .kit import LAST, RUN, SALT, TASK, WG, WG_KEY, Hub, check_answer, refused, run_answer, run_async, store, sync


def test_a_part_opens_only_for_its_kind_task_and_run() -> None:
    sealed = seal.seal(WG_KEY, 3, {"hits": []}, kind="result", wg_id=WG, task_id=TASK, ref=RUN)
    assert seal.epoch_of(sealed) == 3
    assert seal.open_(WG_KEY, sealed, kind="result", wg_id=WG, task_id=TASK, ref=RUN) == {"hits": []}
    for kind, ref in (("state", RUN), ("result", LAST)):
        with pytest.raises(seal.SealError) as failed:
            seal.open_(WG_KEY, sealed, kind=kind, wg_id=WG, task_id=TASK, ref=ref)
        assert failed.value.code == "sealed_invalid"
    with pytest.raises(seal.SealError):
        seal.open_(bytes(32), sealed, kind="result", wg_id=WG, task_id=TASK, ref=RUN)
    for broken in (b"", b"xxxx\x00\x00\x00\x01", sealed[:6]):
        with pytest.raises(seal.SealError):
            seal.open_(WG_KEY, broken, kind="result", wg_id=WG, task_id=TASK, ref=RUN)
    with pytest.raises(seal.SealError) as failed:
        seal.seal(WG_KEY, 1, {}, kind="other", wg_id=WG, task_id=TASK)
    assert failed.value.code == "kind_invalid"


def test_the_digests_are_the_guests() -> None:
    assert seal.digest(SALT, "buy-1") == guest.digest(SALT, "buy-1")
    assert seal.fingerprint(SALT, "buy-1", "warn", "hängt") == guest.fingerprint(SALT, "buy-1", "warn", "hängt")


def test_a_check_has_its_three_parts() -> None:
    plain = seal.check_plain("node", SALT, b"x")
    assert seal.check_parts(plain) == ("node", SALT, b"x")
    broken: object
    for broken in (
        [],
        {"interpreter": "node"},
        {**plain, "interpreter": "ruby"},
        {**plain, "salt": b64u_encode(b"short")},
        {**plain, "script": "!"},
    ):
        with pytest.raises(seal.SealError):
            seal.check_parts(broken)


def test_keys_come_from_the_store(store_dsn: str) -> None:
    async def body() -> None:
        async with store(store_dsn) as context:
            from agent_runner.orgs.db import session as store_session  # noqa: PLC0415

            sealed = seal.seal(WG_KEY, 1, {}, kind="state", wg_id=WG, task_id=TASK, ref=RUN)
            async with store_session(context.pool) as conn:
                assert await seal.sealing_key(conn, sync(Hub()).storage_key, WG) == (1, WG_KEY)
                assert await seal.opening_key(conn, sync(Hub()).storage_key, WG, sealed) == WG_KEY
                later = seal.seal(WG_KEY, 2, {}, kind="state", wg_id=WG, task_id=TASK, ref=RUN)
                with pytest.raises(seal.SealError) as failed:
                    await seal.opening_key(conn, sync(Hub()).storage_key, WG, later)
                assert failed.value.code == "key_missing"
                await conn.execute("DELETE FROM runner.scope_key")
                with pytest.raises(seal.SealError) as failed:
                    await seal.sealing_key(conn, sync(Hub()).storage_key, WG)
                assert failed.value.code == "key_missing"

    run_async(body)


def test_parts_are_read_and_opened(store_dsn: str) -> None:
    async def body() -> None:
        hub = Hub()
        scope = parts.Scope(wg_id=WG, task_id=TASK)
        async with store(store_dsn) as context:
            hub.queue("device-monitor-check-get", check_answer(), refused(404, "not_found"), refused(403, "forbidden"))
            check = await parts.read_check(context, sync(hub), scope, 1)
            assert check == parts.Check("python3", SALT, b"print(1)\n")
            assert await parts.read_check(context, sync(hub), scope, 2) is None
            with pytest.raises(HubRefusal):
                await parts.read_check(context, sync(hub), scope, 3)
            hub.queue(
                "device-monitor-run-sealed",
                run_answer(result={"hits": [], "note": None}, kept={"state": 1}),
                run_answer(state="error", code="exit_nonzero"),
                {**run_answer(), "result_sealed": "AAAA"},
            )
            found = await parts.read_run(context, sync(hub), scope, RUN)
            assert (found.state, found.result, found.kept) == ("ok", {"hits": [], "note": None}, {"state": 1})
            failed = await parts.read_run(context, sync(hub), scope, RUN)
            assert (failed.state, failed.error_code, failed.result, failed.kept) == (
                "error",
                "exit_nonzero",
                None,
                None,
            )
            with pytest.raises(seal.SealError):
                await parts.read_run(context, sync(hub), scope, RUN)
            hub.queue("device-monitor-wake-put", {})
            assert await parts.put(sync(hub), scope.path(f"wakes/{RUN}"), {}) == {}
        with pytest.raises(seal.SealError):
            parts.sealed_bytes(None)

    run_async(body)
