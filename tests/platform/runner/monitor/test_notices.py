"""U-RUN-monitor notices (ADR-940 section 7, P3): a monitor's notice handed to the owner's hosted orchestrator as a
platform prompt with the cause `monitor`, and its report."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.modes import drivers
from agent_runner.monitor import notices, reconcile, runs, wakes
from agent_runner.pings.send import stable_ping_id
from agent_runner.reconcile import wire

from .kit import MAIN, TASK, UNREACHABLE, Hub, refused, run_async, sync

NOTICE = "0193000c-0000-7000-8000-0000000000f7"
ENTRY = {"notice_id": NOTICE, "task_id": TASK, "task_number": 1249, "event": "turn_end", "session_id": MAIN}


def test_the_section_s_notices_are_read() -> None:
    assert notices.section({}) == []
    assert notices.section({"monitor": {"runs": [], "wakes": []}}) == []  # a hub before P3
    [found] = notices.section({"monitor": {"notices": [ENTRY, {**ENTRY, "task_number": None}][:1]}})
    assert found == notices.Notice(NOTICE, TASK, 1249, "turn_end", MAIN)
    assert notices.section({"monitor": {"notices": [{**ENTRY, "task_number": None}]}})[0].task_number is None
    for broken in ({**ENTRY, "event": "hit"}, {**ENTRY, "task_number": True}, {**ENTRY, "task_number": "1"}):
        with pytest.raises(wire.ResponseInvalid):
            notices.section({"monitor": {"notices": [broken]}})


def test_the_prompt_names_the_task_number_and_the_event_only() -> None:
    text = notices.prompt(notices.Notice(NOTICE, TASK, 1249, "turn_end", MAIN))
    assert text.startswith("Monitor task #1249 ended a turn")
    assert "agent-platform task show" in text
    assert text.endswith(notices.RULE)
    for event in notices.EVENTS:
        assert "#?" in notices.prompt(notices.Notice(NOTICE, TASK, None, event, MAIN))


def test_a_notice_is_delivered_with_the_cause_monitor_and_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = Hub()
    monkeypatch.setattr(notices, "runtime", lambda _context: sync(hub))
    delivered: list[tuple[Any, ...]] = []
    outcomes = [True, False, True]

    async def deliver(
        _context: Any, session_id: str, prompt_id: str, text: str, *, line: str, cause: str, actor: str | None = None
    ) -> bool:
        delivered.append((session_id, prompt_id, text, line, cause, actor))
        return outcomes.pop(0)

    monkeypatch.setattr(drivers, "deliver", deliver)
    notice = notices.section({"monitor": {"notices": [ENTRY]}})[0]

    async def body() -> None:
        hub.queue("device-monitor-notice-put", {}, UNREACHABLE)
        assert await notices.deliver(None, notice)
        (session, prompt_id, text, line, cause, actor) = delivered[0]
        assert (session, line, cause, actor) == (MAIN, notices.LINE, "monitor", None)
        assert prompt_id == stable_ping_id(notices.KIND, NOTICE)
        assert "#1249" in text
        assert hub.calls[-1][1] == f"/v1/device/monitor/notices/{NOTICE}"
        assert not await notices.deliver(None, notice)  # the session could not take it now
        assert not await notices.deliver(None, notice)  # the hub did not take the report: listed again
        monkeypatch.setattr(notices, "runtime", lambda _context: None)
        assert not await notices.deliver(None, notice)

    run_async(body)
    assert refused(404, "not_found").status == 404


def test_the_step_starts_each_notice_once(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    async def deliver(_context: Any, notice: notices.Notice) -> bool:
        started.append(notice.notice_id)
        return True

    async def nothing(*_args: Any) -> bool:
        return True

    monkeypatch.setattr(notices, "deliver", deliver)
    monkeypatch.setattr(runs, "execute", nothing)
    monkeypatch.setattr(wakes, "deliver", nothing)

    async def body() -> None:
        context = SimpleNamespace()
        desired = {"monitor": {"api": 1, "runs": [], "wakes": [], "notices": [ENTRY]}}
        await reconcile.monitor_step(SimpleNamespace(context=context, desired=desired))  # type: ignore[arg-type]
        await runs.work_of(context).settle()
        await asyncio.sleep(0)

    run_async(body)
    assert started == [NOTICE]
