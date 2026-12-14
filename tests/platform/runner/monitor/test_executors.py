"""U-RUN-monitor executors (ADR-940 sections 2, 4 and 8): the four operations of a monitor's session."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.monitor import executors, seal
from agent_runner.operations.extensions import OperationContext, OperationFailed

from .kit import (
    MAIN,
    RUN,
    SALT,
    TASK,
    UNREACHABLE,
    WG,
    WG_KEY,
    Guest,
    Hub,
    check_answer,
    refused,
    run_answer,
    run_async,
    sync,
)
from .kit import store as stored

OPERATION = "0193000c-0000-7000-8000-0000000000f1"


def _ctx(context: Any, params: dict[str, Any]) -> OperationContext:
    operation: Any = SimpleNamespace(id=OPERATION, task_id=TASK, wg_id=WG, session_id=MAIN)
    session: Any = SimpleNamespace(id=MAIN, task_id=TASK, wg_id=WG, vm_id="vm-00000001")
    return OperationContext(
        context=context,
        operation=operation,
        session=session,
        params=params,
        data={},
        attempt=1,
        env=None,
    )


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(executors, "runtime", lambda _context: sync(found))
    return found


@pytest.fixture
def guest(monkeypatch: pytest.MonkeyPatch) -> Guest:
    found = Guest()

    async def guest_for(_env: Any, _session: Any) -> Guest:
        return found

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return found


async def _fails(call: Any, ctx: OperationContext) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await call(ctx)
    return failed.value


def test_a_first_check_draws_the_salt_and_a_later_one_keeps_it(store_dsn: str, hub: Hub, guest: Guest) -> None:
    async def body() -> None:
        async with stored(store_dsn) as context:
            hub.queue("device-monitor-check-get", refused(404, "not_found"))
            hub.queue("device-monitor-check-put", {"version": 1})
            result = await executors.set_check(_ctx(context, {"path": "monitor/check.py"}))
            _method, _target, first = hub.calls[-1]
            assert result == {"version": 1, "size": 9, "sha256": first["sha256"]}
            raw = b64u_decode(first["sealed"])
            assert hashlib.sha256(raw).hexdigest() == first["sha256"]
            assert first["first"] is True
            assert first["operation_id"] == OPERATION
            opened = seal.open_(WG_KEY, raw, kind="check", wg_id=WG, task_id=TASK)
            assert seal.check_parts(opened)[0] == "python3"
            assert guest.calls == [("check", (MAIN, "monitor/check.py"))]
            hub.queue("device-monitor-check-get", check_answer())
            hub.queue("device-monitor-check-put", {"version": 2})
            again = await executors.set_check(_ctx(context, {"path": "c.sh", "interpreter": "bash"}))
            assert again["version"] == 2
            later = hub.calls[-1][2]
            parts = seal.check_parts(
                seal.open_(WG_KEY, b64u_decode(later["sealed"]), kind="check", wg_id=WG, task_id=TASK)
            )
            assert (parts[0], parts[1], later["first"]) == ("bash", SALT, False)

    run_async(body)


def test_a_check_that_cannot_be_published(
    store_dsn: str, hub: Hub, guest: Guest, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        async with stored(store_dsn) as context:
            ctx = _ctx(context, {"path": "monitor/check.py"})
            hub.queue("device-monitor-check-get", check_answer(), check_answer(), check_answer(), check_answer())
            hub.queue(
                "device-monitor-check-put",
                refused(409, "conflict", reason="check_exists"),
                refused(409, "conflict", reason="monitor_off"),
                refused(403, "forbidden"),
                UNREACHABLE,
            )
            exists = await _fails(executors.set_check, ctx)
            assert (exists.code, exists.retryable) == ("upstream_error", True)
            off = await _fails(executors.set_check, ctx)
            assert (off.code, off.message) == ("not_found", executors.MODE_OFF)
            # the hub refuses `monitor_off` for a mode that is off and for a closed task: the text names both
            assert "mode monitor is off" in executors.MODE_OFF
            assert "task is closed" in executors.MODE_OFF
            assert (await _fails(executors.set_check, ctx)).code == "upstream_error"
            assert (await _fails(executors.set_check, ctx)).code == "hub_unreachable"
            hub.queue("device-monitor-check-get", refused(503, "unavailable"), {**check_answer(), "sealed": "AAAA"})
            assert (await _fails(executors.set_check, ctx)).code == "hub_unreachable"
            assert (await _fails(executors.set_check, ctx)).message == executors.NOT_OPENED
            for answer, code in (
                (GuestRefused("monitor", 413, "size_exceeded"), "size_exceeded"),
                (GuestUnreachable("monitor"), "upstream_error"),
                ({"script": "", "size": 0}, "upstream_error"),
                ({"script": "!", "size": 1}, "upstream_error"),
            ):
                guest.check = answer
                assert (await _fails(executors.set_check, ctx)).code == code
            guest.check = {"script": b64u_encode(b"x"), "size": 1}
            hub.queue("device-monitor-check-get", refused(404, "not_found"))
            async with context.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.scope_key")
            missing = await _fails(executors.set_check, ctx)
            assert (missing.code, missing.retryable) == ("upstream_error", True)

            async def no_guest(_env: Any, _session: Any) -> Guest:
                raise snapshot.NoGuest

            monkeypatch.setattr(snapshot, "guest_for", no_guest)
            assert (await _fails(executors.set_check, ctx)).retryable

    run_async(body)


def test_a_run_s_result_is_opened(store_dsn: str, hub: Hub) -> None:
    async def body() -> None:
        async with stored(store_dsn) as context:
            hit = {"key": "buy-1", "severity": "warn", "text": "hangs", "data": {"n": 1}}
            hub.queue(
                "device-monitor-run-sealed",
                run_answer(result={"hits": [hit], "note": "n"}),
                run_answer(state="error", code="exit_nonzero"),
                run_answer(result=[]),
                refused(404, "not_found"),
                {**run_answer(), "state_sealed": "AAAA"},
            )
            ctx = _ctx(context, {"run_id": RUN})
            assert await executors.result(ctx) == {
                "run_id": RUN,
                "outcome": "ok",
                "error_code": None,
                "hits": [hit],
                "note": "n",
            }
            failed = await executors.result(ctx)
            assert (failed["outcome"], failed["error_code"], failed["hits"]) == ("error", "exit_nonzero", [])
            assert (await executors.result(ctx))["hits"] == []
            assert (await _fails(executors.result, ctx)).code == "not_found"
            assert (await _fails(executors.result, ctx)).message == executors.NOT_OPENED

    run_async(body)


def test_a_key_is_muted_by_its_digest(store_dsn: str, hub: Hub) -> None:
    async def body() -> None:
        async with stored(store_dsn) as context:
            hub.queue("device-monitor-check-get", check_answer(), check_answer(), check_answer())
            hub.queue(
                "device-monitor-mute-put",
                {"acked": False, "muted_until": "9999-12-31T00:00:00.000Z"},
                {"acked": True, "muted_until": None},
                refused(404, "not_found"),
            )
            muted = await executors.mute(_ctx(context, {"key": "buy-1"}))
            assert muted == {"acked": False, "muted_until": "9999-12-31T00:00:00.000Z"}
            _method, target, sent = hub.calls[-1]
            assert target.endswith(f"/monitor/mutes/{seal.digest(SALT, 'buy-1')}")
            assert sent == {"operation_id": OPERATION, "ack": False}
            await executors.mute(_ctx(context, {"key": "buy-1", "hours": 4, "ack": True}))
            assert hub.calls[-1][2] == {"operation_id": OPERATION, "ack": True, "hours": 4}
            unknown = await _fails(executors.mute, _ctx(context, {"key": "none"}))
            assert (unknown.code, unknown.message) == ("not_found", executors.NO_HIT)
            hub.queue("device-monitor-check-get", refused(404, "not_found"))
            no_check = await _fails(executors.mute, _ctx(context, {"key": "buy-1"}))
            assert (no_check.code, no_check.message) == ("not_found", executors.NO_CHECK)

    run_async(body)


def test_the_interval_is_set(store_dsn: str, hub: Hub) -> None:
    async def body() -> None:
        async with stored(store_dsn) as context:
            hub.queue("device-monitor-interval-put", {"interval_s": 300}, refused(429, "rate_limited"))
            assert await executors.configure(_ctx(context, {"interval_s": 300})) == {"interval_s": 300}
            assert hub.calls[-1][2] == {"operation_id": OPERATION, "interval_s": 300}
            assert (await _fails(executors.configure, _ctx(context, {"interval_s": 300}))).retryable

    run_async(body)


def test_without_the_hub_s_runtime_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executors, "runtime", lambda _context: None)

    async def body() -> None:
        failed = await _fails(executors.configure, _ctx(None, {"interval_s": 300}))
        assert (failed.code, failed.retryable) == ("hub_unreachable", True)

    run_async(body)
    assert set(executors.EXECUTORS) == {"monitor.set_check", "monitor.result", "monitor.mute", "monitor.configure"}
