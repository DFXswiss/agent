"""U-RUN-rules: the runner carries the hub's early-stop rule to its guests, the guest's early stop to the hub and the
hub's continuation to the session (#2194; `agent_runner.rules.early_stop`, `agent_runner.sessions.journal.
stopped_early`, `agent_runner.notices.delivery`), the pattern of the moved-target rule (ADR-1316 P9b).

The device state names the rule's version only while the hub's switch `work_through` is on; the runner fetches the
rule once per version and hands it to every main session of a guest that applies it. It holds no rule of its own: a
rule it cannot fetch or use is not held, and a hub that names no version (an older hub, or the switch off) leaves the
sessions without one - as before the change.
"""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.earlystop import rule as hub_rule
from agent_runner.modes import drivers
from agent_runner.notices import delivery
from agent_runner.prompts import speaker
from agent_runner.rules import early_stop, session_request
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.credentials.test_moved_target_rule import Client, Log, session
from tests.platform.runner.notices.test_delivery import KEY, LINE, PROMPT, SESSION, TEXT, Hub
from tests.platform.runner.notices.test_delivery import context as notices_context

RULE = json.loads(json.dumps(hub_rule.RULE))
EARLY = {"id": KEY, "kind": "early_stop", "session_id": SESSION, "prompt_id": PROMPT, "text": TEXT, "line": LINE}
EARLY_NOTICE = {**EARLY, "covers": [KEY]}
RESULTS: list[bool] = []
"""Whether the next hand-overs are taken (`handed`)."""
RESTS: list[bool] = []
"""What `delivery.rests` answers for the next notices of `TURN_BOUND` (True when empty)."""


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    """The hub's end of the notices routes, as in the notices suite (`test_delivery.hub`)."""
    found = Hub()
    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=found))
    return found


@pytest.fixture
def handed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The prompts handed through the wake of working modes, as in the notices suite (`test_delivery.handed`)."""
    calls: list[Any] = []

    async def deliver(context: Any, session_id: str, prompt_id: str, text: str, *, line: str, cause: str) -> bool:
        calls.append((session_id, prompt_id, text, line, cause))
        return bool(RESULTS.pop(0))

    async def rest(_context: Any, _session_id: str) -> bool:
        return RESTS.pop(0) if RESTS else True

    monkeypatch.setattr(drivers, "deliver", deliver)
    monkeypatch.setattr(delivery, "rests", rest)
    RESTS[:] = []
    return calls


@pytest.fixture(autouse=True)
def _no_rule() -> Any:
    early_stop.forget()
    yield
    early_stop.forget()


def context(monkeypatch: pytest.MonkeyPatch, answer: Any) -> tuple[Any, Client]:
    client = Client(answer)
    monkeypatch.setattr(early_stop, "runtime", lambda _context: SimpleNamespace(client=client))
    return SimpleNamespace(log=Log(), pool=None), client


def test_the_rule_is_fetched_once_per_version(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, client = context(monkeypatch, RULE)
    desired = {early_stop.FIELD: hub_rule.VERSION}
    asyncio.run(early_stop.take(ctx, desired))
    asyncio.run(early_stop.take(ctx, desired))
    assert client.calls == [("GET", early_stop.TARGET)]
    assert early_stop.held() == RULE
    assert ctx.log.lines == [f"runner.rules early_stop_rule version={hub_rule.VERSION}\n"]
    client.answer = {**RULE, "version": hub_rule.VERSION + 1}
    asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION + 1}))
    assert len(client.calls) == 2
    assert early_stop.held() == client.answer


@pytest.mark.parametrize(
    "answer",
    [
        HubTransportError("down"),
        HubRefusal(404, "not_found"),  # the route of a hub whose switch went off meanwhile
        {"version": hub_rule.VERSION},  # no patterns
        {**RULE, "version": hub_rule.VERSION + 1},  # another version than the device state names
        {**RULE, "closing_sentences": 0},  # a number of the hub's out of the contract's form
        {key: value for key, value in RULE.items() if key != "question_sentences"},  # no number: none of its own
        [RULE],
    ],
)
def test_a_rule_that_cannot_be_fetched_or_used_is_not_held(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    ctx, _client = context(monkeypatch, answer)
    asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION}))
    assert early_stop.held() is None
    assert ctx.log.lines[-1].startswith("runner.rules early_stop_unusable")


def test_a_hub_that_names_no_version_leaves_the_sessions_without_a_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """An older hub, or the switch `work_through` off: the device state does not name the field, and the rule held
    before is dropped, so no session started from then on gets one."""
    ctx, client = context(monkeypatch, RULE)
    asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION}))
    asyncio.run(early_stop.take(ctx, {}))
    asyncio.run(early_stop.take(ctx, None))  # no device state: nothing changes
    assert early_stop.held() is None
    assert len(client.calls) == 1
    request: dict[str, Any] = {}
    asyncio.run(early_stop.amend(ctx, session(), request))
    assert request == {}


def test_without_a_hub_connection_nothing_is_fetched(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, client = context(monkeypatch, RULE)
    monkeypatch.setattr(early_stop, "runtime", lambda _context: None)
    asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION}))
    assert (client.calls, early_stop.held()) == ([], None)


@pytest.mark.parametrize(("depth", "applies", "expected"), [(0, True, True), (1, True, False), (0, False, False)])
def test_the_rule_goes_with_a_main_session_of_a_guest_that_applies_it(
    monkeypatch: pytest.MonkeyPatch, depth: int, applies: bool, expected: bool
) -> None:
    """A subagent gets no rule (it reports to its main agent); an older guest neither (its contract is closed)."""
    ctx, _client = context(monkeypatch, RULE)
    asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION}))

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        assert feature.name == "WORK-THROUGH"
        return applies

    monkeypatch.setattr(early_stop, "current_guest", current_guest)
    request: dict[str, Any] = {}
    asyncio.run(early_stop.amend(ctx, session(depth), request))
    assert ("early_stop_rule" in request) is expected
    if expected:
        assert request["early_stop_rule"] == RULE


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    found = {item.name: item for item in request_amenders()}
    assert found["rules.early_stop"].amend is early_stop.amend
    assert found["rules.early_stop"].on_resume
    names = [item.name for item in session_request.AMENDERS]
    assert names.index("rules.early_stop") == names.index("rules.moved_target") - 1


# -- the hub's continuation -----------------------------------------------------------------------------------------


def test_a_continuation_is_handed_as_a_platform_notice_and_reported(hub: Hub, handed: list[Any]) -> None:
    """A notice of the kind `early_stop` is handed unchanged with the hub's line after the platform's prefix (an
    instruction of the platform, not of a person), and reported `delivered` with its covers - what an older runner
    drops."""
    hub.listed += [{"notices": [EARLY_NOTICE]}]
    hub.posted += [{"state": "delivered"}]
    RESULTS[:] = [True]
    ctx = notices_context()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert delivery.CAUSES["early_stop"] == "branch"
    assert handed == [(SESSION, PROMPT, TEXT, speaker.check(speaker.PLATFORM + LINE), "branch")]
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "early_stop", "outcome": "delivered", "session_id": SESSION, "covers": [KEY]}]
    assert {"early_stop", "moved_target"} <= delivery.TURN_BOUND & delivery.REPORT_UNLISTED


def test_a_continuation_is_held_while_the_session_no_longer_rests_at_its_turn_end(hub: Hub, handed: list[Any]) -> None:
    """An instruction of a person that waits for the session, or a turn that began meanwhile, comes first: the
    continuation is reported `held` and never handed, and the hub stops listing it once it learns of the new turn."""
    hub.listed += [{"notices": [EARLY_NOTICE]}]
    hub.posted += [{"state": "open"}]
    RESULTS[:] = [True]
    RESTS[:] = [False]
    ctx = notices_context()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    assert handed == []
    assert [call[2]["outcome"] for call in hub.calls if call[0] == "POST"] == ["held"]


def test_the_rules_platform_pattern_is_the_runners_sender_line_of_the_platform() -> None:
    """Review 1 of #2194 at 9318e82: the hub's pattern `platform` copies `agent_runner.prompts.speaker.PLATFORM`; it
    matches that prefix and every sender line the runner builds from it - the continuations, the branch notice, the
    wake, the obligation and the lines of the hub's notices it hands with the prefix - and no line of a person."""
    pattern = re.compile(hub_rule.RULE["patterns"]["platform"])
    assert pattern.pattern.startswith("^")  # the start of the sender line, never a match inside a person's line
    assert pattern.fullmatch(speaker.PLATFORM)
    lines = [value for name, value in vars(speaker).items() if name.startswith("PLATFORM") and isinstance(value, str)]
    assert speaker.PLATFORM_CONTINUATION in lines
    lines += [drivers.WAKE_LINE, speaker.PLATFORM + hub_rule.HANDED_LINE, speaker.check(speaker.PLATFORM + LINE)]
    for line in lines:
        assert line.startswith(speaker.PLATFORM), line
        assert pattern.match(line), line
    person = speaker.PREFIX + "an instruction of Jane (member 0193000b-0000-7000-8000-000000000043)"
    assert pattern.match(person) is None
