"""U-RUN-quota (ADR-092 section 2, 05-runner.md section 10.6; `quota.renewal`, step 3): once the provider answered a
renewal, the row of the store is the only copy of the new login. Whatever fails after that - the mark of a renewal after
a `401`, the write to the hub, the end of the connection, the end of the daemon - the login is stored and reaches the
hub without another request to the provider. What sealing needs is read before the request. One rule for every login of
either agent program."""

from __future__ import annotations

import asyncio
import contextlib
import io
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.quota import refusals, renewal

from .test_passing_renewal_failures import EVERY_LOGIN, NOW, Provider, Scene, run

SOON = 600
"""Longer than every pause after a failed try together with the early tries of a reading."""


async def rounds(scene: Scene, start: int, end: int) -> None:
    for at in range(start, end, 30):
        await scene.tick(NOW + at)


@EVERY_LOGIN
@pytest.mark.parametrize("follow_up", ["mark", "write", "connection"])
def test_a_renewal_whose_follow_up_fails_keeps_the_new_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, follow_up: str
) -> None:
    closed: list[bool] = []

    async def broken(*_args: Any, **_options: Any) -> Any:
        raise RuntimeError("follow-up")

    def closing(provider: Provider) -> httpx.AsyncClient:
        class Closing(httpx.MockTransport):
            async def aclose(self) -> None:
                if provider.asked and not closed:
                    closed.append(True)
                    raise RuntimeError("connection")

        return httpx.AsyncClient(transport=Closing(provider.handler))

    if follow_up == "connection":
        monkeypatch.setattr(Provider, "client", closing)

    async def body(scene: Scene, provider: Provider) -> None:
        with monkeypatch.context() as patch:
            if follow_up == "mark":
                patch.setattr(refusals, "note_renewed", broken)
            if follow_up == "write":
                patch.setattr(cache, "put_renewal", broken)
                patch.setattr(subscriptions, "put_sealed", broken)
            with contextlib.suppress(RuntimeError):  # it ends the round of the first program's poller
                await scene.tick(NOW)
        assert provider.asked == 1
        await rounds(scene, 30, SOON)
        assert provider.asked == 1
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["refresh_token"]) == ("access-1", "refresh-1")
        assert provider.reads[-1] == "access-1"
        assert await scene.causes() == []
        assert closed == ([True] if follow_up == "connection" else [])
        noted = "runner.renewal renewal_not_noted" in scene.env.log()
        assert noted is (follow_up == "mark")

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_key_that_is_missing_is_found_before_the_provider_is_asked(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    async def missing(*_args: Any, **_options: Any) -> Any:
        raise cache.CredentialUnavailable("key_missing")

    async def body(scene: Scene, provider: Provider) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(cache, "sealer", missing)
            await scene.tick(NOW)
        assert (provider.asked, await scene.items()) == (0, [])
        assert "stage=key reason=key_missing" in scene.env.log()
        await rounds(scene, 30, SOON)
        assert (provider.asked, provider.reads[-1]) == (1, "access-1")
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_stop_during_the_request_keeps_the_new_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    asked, answers = asyncio.Event(), asyncio.Event()

    def waiting(provider: Provider) -> httpx.AsyncClient:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.method != "GET":
                asked.set()
                await answers.wait()
            return provider.handler(request)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(Provider, "client", waiting)

    async def body(scene: Scene, provider: Provider) -> None:
        task = asyncio.create_task(scene.tick(NOW))
        await asked.wait()
        task.cancel()
        await asyncio.wait([task], timeout=0.05)
        assert not task.done()
        answers.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert provider.asked == 1
        scene.start()
        await rounds(scene, 30, SOON)
        assert provider.asked == 1
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["refresh_token"]) == ("access-1", "refresh-1")
        assert provider.reads[-1] == "access-1"

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_no_request_begins_while_the_daemon_stops(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        scene.env.context.stopping = asyncio.Event()
        scene.env.context.stopping.set()
        await scene.tick(NOW)
        assert provider.asked == 0
        assert "reason=stopping" in scene.env.log()
        scene.env.context.stopping.clear()
        await rounds(scene, 30, SOON)
        assert (provider.asked, provider.reads[-1]) == (1, "access-1")

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("fails", [False, True])
def test_the_storing_ends_although_its_task_is_cancelled(fails: bool) -> None:
    log = io.StringIO()

    async def main() -> None:
        begun, goes_on = asyncio.Event(), asyncio.Event()
        stored: list[bool] = []

        async def storing() -> None:
            begun.set()
            await goes_on.wait()
            if fails:
                raise RuntimeError("store")
            stored.append(True)

        task = asyncio.create_task(renewal.to_end(SimpleNamespace(log=log), storing()))
        await begun.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        goes_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stored == ([] if fails else [True])
        assert ("renewal_failed_at_stop error=RuntimeError" in log.getvalue()) is fails

    asyncio.run(main())
