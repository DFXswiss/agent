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


NEWER = "0193000c-0000-7000-8000-0000000000f8"
OTHER_SESSION = "0193000c-0000-7000-8000-0000000000f9"
SECOND = {**ENTRY, "notice_id": NEWER, "task_id": OTHER_SESSION, "task_number": 1250, "event": "degraded"}


def test_the_prompt_names_the_task_number_and_the_event_only() -> None:
    text = notices.prompt(notices.Batch(MAIN, (notices.Notice(NOTICE, TASK, 1249, "turn_end", MAIN),)))
    assert text.startswith("Monitor task #1249 ended a turn")
    assert "agent-platform task show" in text
    assert text.endswith(notices.RULE)
    for event in notices.EVENTS:
        assert "#?" in notices.prompt(notices.Batch(MAIN, (notices.Notice(NOTICE, TASK, None, event, MAIN),)))


def test_an_owner_s_notices_are_one_batch_and_one_prompt() -> None:
    other = {**ENTRY, "notice_id": OTHER_SESSION, "session_id": OTHER_SESSION}
    listed = notices.section({"monitor": {"notices": [ENTRY, other, SECOND]}})
    first, second = notices.batches(listed)
    assert (first.session_id, [n.notice_id for n in first.notices], first.key) == (MAIN, [NOTICE, NEWER], NEWER)
    assert (second.session_id, second.key) == (OTHER_SESSION, OTHER_SESSION)
    text = notices.prompt(first)
    assert text.startswith("2 monitor tasks have reports:\n- Monitor task #1249 ended a turn")
    assert "\n- Monitor task #1250 is degraded" in text
    assert text.count(notices.RULE) == 1


def test_a_batch_is_delivered_with_the_cause_monitor_and_reported_once(monkeypatch: pytest.MonkeyPatch) -> None:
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
    [batch] = notices.batches(notices.section({"monitor": {"notices": [ENTRY, SECOND]}}))

    async def body() -> None:
        hub.queue("device-monitor-notice-put", {}, UNREACHABLE)
        assert await notices.deliver(None, batch)
        [(session, prompt_id, text, line, cause, actor)] = delivered
        assert (session, line, cause, actor) == (MAIN, notices.LINE, "monitor", None)
        assert prompt_id == stable_ping_id(notices.KIND, NEWER)
        assert "#1249" in text
        assert "#1250" in text
        [report] = [call for call in hub.calls if call[0] == "PUT"]
        assert report[1] == f"/v1/device/monitor/notices/{NEWER}"
        assert report[2] == {"notices": [NOTICE, NEWER]}
        assert not await notices.deliver(None, batch)  # the session could not take it now
        assert not await notices.deliver(None, batch)  # the hub did not take the report: listed again
        monkeypatch.setattr(notices, "runtime", lambda _context: None)
        assert not await notices.deliver(None, batch)

    run_async(body)
    assert refused(404, "not_found").status == 404


def test_the_step_starts_each_batch_once(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    async def deliver(_context: Any, batch: notices.Batch) -> bool:
        started.append(batch.key)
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
