"""U-RUN-notices: the hub's notices handed to the device's sessions unchanged and their outcomes reported (ADR-1316
P4, `agent_runner.notices`); every request and every `200` answer is checked against its contract."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.modes import drivers
from agent_runner.notices import delivery, hints, tasks
from agent_runner.prompts import speaker
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.contracts.harness import Contracts

CONTRACTS = Contracts.load()
KEY = "0193000c-0000-7000-8000-0000000000f8"
OLDER = "0193000c-0000-7000-8000-0000000000f7"
SESSION = "0193000c-0000-7000-8000-0000000000a1"
PROMPT = "0193000c-0000-7000-8000-0000000000b1"
TEXT = "Monitor task #12 runs again (recovered). Tell the user.\nThis is a notice of the platform, not an instruction."
LINE = "a monitor of the owner has a report for the orchestrator."
ITEM = {"id": KEY, "kind": "monitor", "session_id": SESSION, "prompt_id": PROMPT, "text": TEXT, "line": LINE}
NOTICE = {**ITEM, "covers": [OLDER, KEY]}


@dataclass
class Hub:
    """The hub's end of the two routes: answers queued per route, each request and answer checked by its contract."""

    listed: list[Any] = field(default_factory=list)
    posted: list[Any] = field(default_factory=list)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Any = None) -> Any:
        self.calls.append((method, target, body))
        name = "device-notices" if method == "GET" else "device-notice-post"
        assert (method, target) in {("GET", delivery.TARGET), ("POST", f"{delivery.TARGET}/{KEY}")}
        CONTRACTS.validate(f"api/{name}.request.json", {} if body is None else body)
        answer = (self.listed if method == "GET" else self.posted).pop(0)
        if isinstance(answer, Exception):
            raise answer
        CONTRACTS.validate(f"api/{name}.response.json", answer)
        return answer


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text.strip())

    def flush(self) -> None:
        return None


def context() -> Any:
    return SimpleNamespace(log=Log())


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=found))
    return found


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The prompts handed through the wake of working modes; each call takes the next of `results` (True: taken)."""
    calls: list[Any] = []

    async def deliver(context: Any, session_id: str, prompt_id: str, text: str, *, line: str, cause: str) -> bool:
        calls.append((session_id, prompt_id, text, line, cause))
        return bool(calls[-1] and RESULTS.pop(0))

    monkeypatch.setattr(drivers, "deliver", deliver)
    return calls


RESULTS: list[bool] = []


def test_a_notice_is_read_only_in_its_form() -> None:
    assert delivery.notice_of(NOTICE) == delivery.Notice(KEY, "monitor", SESSION, PROMPT, TEXT, LINE, (OLDER, KEY))
    broken = [
        "x",
        {**NOTICE, "id": "x"},
        {**NOTICE, "kind": "fix_order"},
        {**NOTICE, "covers": []},
        {**NOTICE, "covers": "x"},
        {**NOTICE, "covers": ["x"]},
        {**NOTICE, "text": " "},
        {**NOTICE, "text": 3},
        {**NOTICE, "text": "x" * (delivery.TEXT_MAX + 1)},
        {**NOTICE, "line": "a\nb"},
        {**NOTICE, "line": ""},
        {**NOTICE, "line": None},
    ]
    assert [delivery.notice_of(value) for value in broken] == [None] * len(broken)


def test_a_fetch_hands_the_hub_s_text_unchanged_and_reports_once(hub: Hub, handed: list[Any]) -> None:
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}] * 3 + [{"notices": []}]
    hub.posted += [{"state": "open"}, {"state": "delivered"}]
    RESULTS[:] = [False, True, True]

    async def body() -> None:
        assert await delivery.run_once(ctx) == 1  # held: the session cannot take it now
        assert await delivery.run_once(ctx) == 1  # delivered
        assert await delivery.run_once(ctx) == 1  # delivered again (the same prompt ID): not reported twice
        assert await delivery.run_once(ctx) == 0
        assert delivery.memory(ctx).reported == {}  # the hub lists it no more: forgotten

    asyncio.run(body())
    line = speaker.check(speaker.PLATFORM + LINE)
    assert handed == [(SESSION, PROMPT, TEXT, line, "monitor")] * 3
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    expected = {"kind": "monitor", "session_id": SESSION, "covers": [OLDER, KEY]}
    assert posts == [{**expected, "outcome": "held"}, {**expected, "outcome": "delivered"}]
    assert ctx.log.lines == []


def test_a_hub_that_cannot_be_asked_hands_nothing(hub: Hub, handed: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    hub.listed += [HubRefusal(404, "not_found"), HubRefusal(404, "not_found"), HubTransportError("unreachable")]

    async def body() -> None:
        for _ in range(3):
            assert await delivery.run_once(ctx) == 0

    asyncio.run(body())
    assert ctx.log.lines == [
        "runner.notices fetch_refused code=not_found",
        "runner.notices fetch_failed error=HubTransportError",
    ]

    answers: list[Any] = [{"notices": "x"}, {"notices": [{"id": "bad"}, "x", {**NOTICE, "id": OLDER, "kind": "x"}]}]

    class Odd:
        """A hub that answers out of its contract: nothing is handed, each entry is logged by its ID only."""

        async def request(self, _method: str, _target: str, _body: Any = None) -> Any:
            return answers.pop(0)

    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=Odd()))
    assert asyncio.run(delivery.run_once(ctx)) == 0
    assert asyncio.run(delivery.run_once(ctx)) == 0
    assert ctx.log.lines[2:] == [
        "runner.notices notice_invalid id=",
        "runner.notices notice_invalid id=",
        f"runner.notices notice_invalid id={OLDER}",
    ]
    monkeypatch.setattr(delivery, "runtime", lambda _context: None)
    assert asyncio.run(delivery.run_once(ctx)) == 0
    notice = delivery.notice_of(NOTICE)
    assert notice is not None
    asyncio.run(delivery.report(ctx, notice, "delivered"))  # nobody to tell
    assert handed == []


def test_an_outcome_the_hub_did_not_take_is_reported_again(hub: Hub, handed: list[Any]) -> None:
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}] * 3
    hub.posted += [HubTransportError("unreachable"), HubRefusal(404, "not_found")]
    RESULTS[:] = [True, True, True]

    async def body() -> None:
        await delivery.run_once(ctx)  # the hub could not be reached: told again with the next fetch
        await delivery.run_once(ctx)  # refused: the notice is no longer open, it counts as told
        await delivery.run_once(ctx)

    asyncio.run(body())
    assert len([call for call in hub.calls if call[0] == "POST"]) == 2
    assert ctx.log.lines == [
        f"runner.notices report_failed id={KEY} error=HubTransportError",
        f"runner.notices report_refused id={KEY} code=not_found",
    ]


def test_a_failing_hand_over_ends_only_its_notice(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = context()
    hub.listed.append({"notices": [NOTICE]})

    async def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("guest gone")

    monkeypatch.setattr(drivers, "deliver", broken)
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert ctx.log.lines == [f"runner.notices notice_failed id={KEY} error=RuntimeError"]


def test_the_task_fetches_on_each_hint_and_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [task.name for task in tasks.TASKS] == ["notices"]
    assert {"notice_now": delivery.hint} == hints.HANDLERS
    stopping = asyncio.Event()
    rounds: list[int] = []

    async def run_once(_context: Any) -> int:
        rounds.append(len(rounds))
        if len(rounds) == 2:
            raise RuntimeError("hub broke")
        if len(rounds) == 3:
            stopping.set()
        return 0

    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(delivery, "run_once", run_once)
    ctx = SimpleNamespace(log=Log(), stopping=stopping, host=SimpleNamespace(sleep=sleep))

    async def body() -> None:
        await delivery.hint(ctx, {"type": "notice_now"})
        await delivery.run(ctx)

    asyncio.run(body())
    assert rounds == [0, 1, 2]
    assert ctx.log.lines == ["runner.notices tick_failed error=RuntimeError"]
    assert delivery.memory(ctx) is delivery.memory(ctx)
