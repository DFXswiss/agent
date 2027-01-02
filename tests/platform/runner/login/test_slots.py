"""U-RUN-login (rule E-76): a device reports its automatic sign-ins and its free memory and runs those the hub admits
(`login.slots`); it has no number and no order of its own. A wait costs a request no time, and a login that falls back
to the person holds no place."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_doubles.login_cli.authpage import Scenario
from agent_runner.login import memory, slots
from agent_runner.login.relay import LoginFailed
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import WALL, every_place, ms, seal_request
from ..settle import until
from .conftest import FAST, Login, Provider, Run, mailbox_body, run_request

Json = dict[str, Any]


def waiting(place: int = 1, expires_at: str | None = None) -> Json:
    return {"admitted": False, "place": place, "expires_at": expires_at}


RUNS: Json = {"admitted": True, "place": None, "expires_at": None}


class Hub:
    """The hub's side: `decide` gives the answer per sign-in, an error in `errors` comes first; `again` says for a
    report whether the hub wants a new round."""

    def __init__(self) -> None:
        self.reports: list[Json] = []
        self.errors: list[Exception] = []
        self.decide: Callable[[Json], Json | None] = lambda _item: RUNS
        self.again: Callable[[Json], bool] = lambda _body: False

    async def request(self, method: str, target: str, body: Json) -> Json:
        assert (method, target) == ("POST", "/v1/device/sign-in-places")
        self.reports.append(body)
        if self.errors:
            raise self.errors.pop(0)
        decided = [(item, self.decide(item)) for item in body["sign_ins"]]
        places = [{"id": item["id"], **found} for item, found in decided if found is not None]
        after = {"id": body["sign_ins"][-1]["id"]} if body.get("more") else None
        return {"places": places, "after": after, "again": self.again(body)}


class Device:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub = Hub()
        self.lines: list[str] = []
        self.context = SimpleNamespace(log=io.StringIO())
        self.free: int | None = 4096
        monkeypatch.setattr(slots, "runtime", lambda _context: SimpleNamespace(client=self.hub))
        monkeypatch.setattr(memory, "available_mib", lambda: self.free)
        monkeypatch.setattr(slots, "PERIOD_S", 0.02)
        monkeypatch.setattr(slots, "RETRY_S", 0.01)

    def sign_in(self, name: str, kind: str = slots.RENEWAL, **options: Any) -> slots.SignIn:
        return slots.SignIn(name, kind, self.lines.append, **options)

    async def hold(self, name: str, free: asyncio.Event, started: list[str]) -> None:
        async with slots.place(self.context, self.sign_in(name)):
            started.append(name)
            await free.wait()

    async def idle(self) -> None:
        """Nothing is held any more and the reports have ended."""
        places = slots.places_for(self.context)
        await until(lambda: places.task is not None and places.task.done(), "the reports ended")


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> Device:
    return Device(monkeypatch)


def run(main: Any) -> None:
    async def bounded() -> None:
        async with asyncio.timeout(20):
            await main()

    asyncio.run(bounded())


def test_the_device_names_what_it_holds_and_runs_what_the_hub_admits(device: Device) -> None:
    async def main() -> None:
        admitted: set[str] = {"b"}
        order = {"a": 1, "c": 2}
        device.hub.decide = lambda item: RUNS if item["id"] in admitted else waiting(order[item["id"]])
        free = asyncio.Event()
        started: list[str] = []
        tasks = [asyncio.create_task(device.hold(name, free, started)) for name in "abc"]
        await until(lambda: started == ["b"], "the admitted one started")
        named = {item["id"]: item["running"] for item in device.hub.reports[-1]["sign_ins"]}
        await until(
            lambda: {"id": "b", "kind": "renewal", "running": True} in device.hub.reports[-1]["sign_ins"],
            "the running one named",
        )
        assert set(named) == {"a", "b", "c"}
        assert device.hub.reports[0]["memory_available_mib"] == 4096
        assert sorted(device.lines) == ["waits_for_a_place place=1", "waits_for_a_place place=2"]  # each once
        admitted.update("c")  # the hub's order counts, whatever came first here
        await until(lambda: started == ["b", "c"], "the next one the hub admits")
        admitted.update("a")
        await until(lambda: started == ["b", "c", "a"], "the last one")
        free.set()
        await asyncio.gather(*tasks)
        await device.idle()
        assert device.hub.reports[-1]["sign_ins"] == []

    run(main)


def test_a_sign_in_that_ends_gives_its_place_back_at_once(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slots, "PERIOD_S", 1000.0)

    async def main() -> None:
        device.hub.decide = lambda item: RUNS if item["id"] != "gone" else waiting()
        with pytest.raises(RuntimeError, match="a failed login"):
            async with slots.place(device.context, device.sign_in("failed")):
                raise RuntimeError("a failed login")
        await device.idle()
        gone = asyncio.create_task(device.hold("gone", asyncio.Event(), []))
        await until(lambda: bool(device.lines), "it waits")
        gone.cancel()
        await asyncio.wait([gone])
        assert gone.cancelled()
        await device.idle()
        assert device.hub.reports[-1]["sign_ins"] == []
        # the next one starts the reports again
        async with slots.place(device.context, device.sign_in("next")):
            pass

    run(main)


def test_a_sign_in_without_a_browser_needs_no_place(device: Device) -> None:
    async def main() -> None:
        async with slots.place(device.context, None):
            pass
        assert device.hub.reports == []

    run(main)


def test_a_sign_in_waits_while_the_hub_cannot_be_reached(device: Device) -> None:
    async def main() -> None:
        device.hub.errors = [
            HubTransportError("hub_unreachable"),
            HubRefusal(503, "unavailable"),
            HubRefusal(429, "rate_limited", retry_after=0),
        ]
        async with slots.place(device.context, device.sign_in("a")):
            assert len(device.hub.reports) == 4
        assert device.lines == []

    run(main)


def test_a_sign_in_that_comes_does_not_cut_the_pause_the_hub_asked_for_short(device: Device) -> None:
    async def main() -> None:
        device.hub.errors = [HubRefusal(429, "rate_limited", retry_after=1)]
        free = asyncio.Event()
        started: list[str] = []
        loop = asyncio.get_running_loop()
        first = asyncio.create_task(device.hold("a", free, started))
        await until(lambda: len(device.hub.reports) == 1, "the refused report")
        refused = loop.time()
        second = asyncio.create_task(device.hold("b", free, started))
        await until(lambda: len(device.hub.reports) == 2, "the report after the pause")
        assert loop.time() - refused > 0.8
        assert {item["id"] for item in device.hub.reports[1]["sign_ins"]} == {"a", "b"}
        await until(lambda: sorted(started) == ["a", "b"], "both started")
        free.set()
        await asyncio.gather(first, second)

    run(main)


@pytest.mark.parametrize("error", [HubRefusal(404, "not_found"), KeyError("places")])
def test_a_hub_that_refuses_the_report_fails_the_waiting_ones_and_no_running_one(
    device: Device, error: Exception
) -> None:
    async def main() -> None:
        code = error.code if isinstance(error, HubRefusal) else "KeyError"
        async with slots.place(device.context, device.sign_in("runs")):
            device.hub.errors = [error]
            with pytest.raises(LoginFailed) as failed:
                async with slots.place(device.context, device.sign_in("waits")):
                    pytest.fail("no place was given")
            assert failed.value.code == "upstream_error"
            assert device.lines == [f"no_place code={code}"]

    run(main)


def test_without_a_connection_to_a_hub_nobody_waits_for_ever(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(slots, "runtime", lambda _context: None)

    async def main() -> None:
        with pytest.raises(LoginFailed):
            async with slots.place(device.context, device.sign_in("a")):
                pytest.fail("no place was given")
        assert device.lines == ["no_place code=LoginFailed"]

    run(main)


def test_a_wait_hands_the_new_expiry_on(device: Device) -> None:
    async def main() -> None:
        found: list[str] = []
        answers = [waiting(1, "t1"), None, waiting(1), {**RUNS, "expires_at": "t2"}]
        device.hub.decide = lambda _item: answers.pop(0) if answers else RUNS
        async with slots.place(device.context, device.sign_in("a", slots.REQUEST, extend=found.append)):
            assert found == ["t1", "t2"]
        assert device.hub.reports[0]["sign_ins"] == [{"id": "a", "kind": "request", "running": False}]

    run(main)


def test_a_list_longer_than_one_report_goes_in_several_so_the_hub_knows_every_sign_in(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device names everything it holds, a login a person asked for first, then by the time the hub named."""
    monkeypatch.setattr(slots, "MOST", 2)
    since = {"d": "1", "c": "2", "b": "3", "a": "4", "z": "5"}
    device.hub.decide = lambda item: {**(RUNS if item["id"] == "z" else waiting()), "since": since[item["id"]]}

    async def main() -> None:
        free = asyncio.Event()
        started: list[str] = []
        tasks = [asyncio.create_task(device.hold(name, free, started)) for name in "cabd"]
        await asyncio.sleep(0)

        async with slots.place(device.context, device.sign_in("z", slots.REQUEST)):
            whole = [
                (None, ["z", "a"], True, 0),
                ({"id": "a"}, ["b", "c"], True, 1),
                ({"id": "c"}, ["d"], False, 1),
                (None, ["z", "d"], True, 1),
                ({"id": "d"}, ["c", "b"], True, 1),
                ({"id": "b"}, ["a"], False, 1),
            ]
            await until(lambda: len(device.hub.reports) >= 6, "two rounds of three reports")
            sent = [
                (report["after"], [item["id"] for item in report["sign_ins"]], report["more"], report["running"])
                for report in device.hub.reports[:6]
            ]
            assert sent == whole
            await until(lambda: len(device.lines) == 4, "the others wait")
        device.hub.decide = lambda _item: RUNS
        await until(lambda: len(started) == 4, "the others run")
        free.set()
        await asyncio.gather(*tasks)
        await device.idle()
        assert device.hub.reports[-1] == {"memory_available_mib": 4096, "sign_ins": []}

    run(main)


def test_a_round_the_hub_wants_again_begins_at_once_and_leaves_the_rest_out(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(slots, "MOST", 1)
    monkeypatch.setattr(slots, "PERIOD_S", 1000.0)

    async def main() -> None:
        # the second of three reports finds a place that became free
        device.hub.again = lambda _body: len(device.hub.reports) == 2
        device.hub.decide = lambda _item: RUNS if len(device.hub.reports) > 2 else waiting()
        free = asyncio.Event()
        started: list[str] = []
        tasks = [asyncio.create_task(device.hold(name, free, started)) for name in "abc"]
        await until(lambda: len(started) == 3, "all run without the next interval")
        assert [item["id"] for report in device.hub.reports for item in report["sign_ins"]] == ["a", "b", "a", "b", "c"]
        free.set()
        await asyncio.gather(*tasks)
        await device.idle()

    run(main)


def test_a_device_without_memory_tells_the_hub_and_the_sign_in_waits_for_its_place_again(device: Device) -> None:
    device.free = memory.LAST_MIB - 1  # gone between the hub's answer and the start

    def decide(item: Json) -> Json:
        if "refused" not in item:
            return RUNS
        device.free = 4096
        return waiting()

    async def main() -> None:
        device.hub.decide = decide
        async with slots.place(device.context, device.sign_in("a")):
            named = {"id": "a", "kind": "renewal", "running": False}
            sent = [report["sign_ins"] for report in device.hub.reports]
            assert sent == [[named], [{**named, "refused": "memory_low"}], [named]]
            assert device.lines == ["place_refused reason=memory_low", "waits_for_a_place place=1"]

    run(main)


def test_a_report_says_when_the_memory_cannot_be_measured(device: Device) -> None:
    device.free = None
    assert slots.Places(device.context).body([]) == {"memory_available_mib": None, "sign_ins": []}


def test_a_person_sees_no_stage_while_the_login_waits_and_its_time_begins_with_its_place(
    store_dsn: str,
    tmp_path: Path,
    doubles: Callable[..., Login],
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(slots, "PERIOD_S", 0.05)
    login = doubles(Scenario(fault="email_page"))

    async def check(run: Run) -> None:
        hub = run.env.hub
        await run.settle()  # the harness's own first request
        # the request is almost 15 minutes old: without the hub's new expiry it would end with `timeout` in a second
        later = ms(WALL + 900)
        hub.places = lambda body: (
            200,
            {"places": [{"id": item["id"], **waiting(1, later)} for item in body["sign_ins"]]},
        )
        body = provider.root(mode="automatic", extended=True)
        request_id = hub.add_request(seal_request(provider.request, body, ts=WALL - 899))
        await run.service.process(request_id)
        await asyncio.sleep(1.5)
        flow = run.service.flows[request_id]
        assert flow.remaining() > 800
        assert run.bodies(request_id) == []
        assert "runner.login started" not in run.env.log()
        assert run.env.log().count("waits_for_a_place place=1") == 1
        hub.places = every_place
        # two stages, the check for humans nobody answers, and the fall-back to the person
        bodies = await run.wait_bodies(4, request_id, seconds=60)
        assert bodies[0] == {"step": "progress", "stage": "browser_started"}
        assert [body["step"] for body in bodies] == ["progress", "progress", "verify", "authorize"]
        assert bodies[-1]["automation"] == "failed"
        # the person's turn now: the place is free again
        await until(lambda: hub.place_reports[-1]["sign_ins"] == [], "the place given back")
        assert {item["kind"] for report in hub.place_reports for item in report["sign_ins"]} == {"request"}

    run_request(
        store_dsn,
        tmp_path,
        "mailbox.check",
        {},
        check,
        **provider.primary(login),
        automation=True,
        records={"mailbox": mailbox_body(login)},
        opts=dataclasses.replace(FAST, verify_wait=1.0, verify_tick=0.2),
    )


def test_the_end_of_a_sign_in_touches_no_other_one(device: Device) -> None:
    async def main() -> None:
        places = slots.places_for(device.context)
        assert slots.places_for(device.context) is places
        old, new = device.sign_in("a"), device.sign_in("a")
        places.held["a"] = new
        places.remove(old)
        assert places.held == {"a": new}
        places.remove(new)
        assert places.held == {}
        slots._unchanged("t")
        if places.task is not None:
            places.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await places.task

    run(main)
