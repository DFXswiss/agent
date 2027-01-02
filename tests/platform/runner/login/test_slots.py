"""U-RUN-login: a device runs a bounded number of automated logins at once (`login.slots`); the others wait in the
order they came, a person sees that theirs waits, and a login that falls back to the person holds no place."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path

import pytest

from agent_doubles.login_cli.authpage import Scenario
from agent_runner.login import slots

from ..credentials.kit import seal_request
from .conftest import FAST, Login, Provider, Run, mailbox_body, run_request


async def _silent() -> None:
    return None


def test_no_more_logins_run_at_once_than_there_are_places_and_they_start_in_order() -> None:
    async def main() -> None:
        running: list[int] = []
        started: list[int] = []
        waited: list[int] = []
        most = 0

        async def login(number: int) -> None:
            nonlocal most

            async def waits() -> None:
                waited.append(number)

            async with slots.place(waits):
                started.append(number)
                running.append(number)
                most = max(most, len(running))
                await asyncio.sleep(0.01)
                running.remove(number)
                if number == 0:
                    raise RuntimeError("a failed login")

        count = 3 * slots.AT_ONCE
        found = await asyncio.gather(*(login(number) for number in range(count)), return_exceptions=True)
        assert [type(item) for item in found] == [RuntimeError, *[type(None)] * (count - 1)]
        assert most == slots.AT_ONCE
        assert started == list(range(count))
        assert waited == list(range(slots.AT_ONCE, count))

    asyncio.run(main())


def test_a_waiting_login_that_ends_takes_no_place() -> None:
    async def main() -> None:
        async def hold(free: asyncio.Event) -> None:
            async with slots.place(_silent):
                await free.wait()

        free = asyncio.Event()
        holders = [asyncio.create_task(hold(free)) for _ in range(slots.AT_ONCE)]
        await asyncio.sleep(0)
        gone = asyncio.create_task(hold(free))
        await asyncio.sleep(0)
        gone.cancel()
        await asyncio.wait([gone])
        assert gone.cancelled()
        async with slots.place(_silent, needed=False):  # a login without a browser never waits
            pass
        free.set()
        await asyncio.gather(*holders)
        async with asyncio.timeout(5):
            await asyncio.gather(*(hold(free) for _ in range(slots.AT_ONCE)))

    asyncio.run(main())


def test_a_person_sees_that_the_login_waits_and_a_fallen_back_login_holds_no_place(
    store_dsn: str,
    tmp_path: Path,
    doubles: Callable[..., Login],
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(slots, "AT_ONCE", 1)
    login = doubles(Scenario(fault="email_page"))

    async def check(run: Run) -> None:
        await run.settle()  # the harness's own first request
        async with slots.place(_silent):
            body = provider.root(mode="automatic", extended=True)
            request_id = run.env.hub.add_request(seal_request(provider.request, body))
            await run.service.process(request_id)
            await run.wait_bodies(1, request_id)
            assert run.bodies(request_id) == [{"step": "progress", "stage": "waiting"}]
            assert "runner.login started" not in run.env.log()
        bodies = await run.wait_bodies(3, request_id)
        assert bodies[1] == {"step": "progress", "stage": "browser_started"}
        assert (bodies[2]["step"], bodies[2]["automation"]) == ("authorize", "failed")
        async with asyncio.timeout(5), slots.place(_silent):  # the person's turn now: the place is free again
            pass

    run_request(
        store_dsn,
        tmp_path,
        "mailbox.check",
        {},
        check,
        **provider.primary(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
        opts=dataclasses.replace(FAST, page_timeout=1.5),
    )
