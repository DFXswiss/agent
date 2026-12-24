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
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agent_hub.earlystop import rule as hub_rule
from agent_runner.modes import drivers
from agent_runner.notices import delivery
from agent_runner.prompts import speaker
from agent_runner.prompts import wake as prompts_wake
from agent_runner.rules import early_stop, session_request
from agent_runner.sessions import records
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sync.http import HubRefusal, HubTransportError
from tests.platform.runner.credentials.test_moved_target_rule import Client, Log, session
from tests.platform.runner.modes.support import MAIN, TASK
from tests.platform.runner.modes.support import session as main_session
from tests.platform.runner.modes.test_drivers import Env, _run
from tests.platform.runner.notices.test_delivery import KEY, LINE, PROMPT, TEXT, Hub
from tests.platform.runner.notices.test_delivery import context as notices_context
from tests.platform.runner.notices.test_early_stop_hand_over import Locking

RULE = json.loads(json.dumps(hub_rule.RULE))
TURN = 1
"""The turn the hub's case names: the main session's first accepted prompt."""
EARLY = {
    "id": KEY,
    "kind": "early_stop",
    "session_id": MAIN,
    "prompt_id": PROMPT,
    "text": TEXT,
    "line": LINE,
    "turn": TURN,
}
EARLY_NOTICE = {**EARLY, "covers": [KEY]}
EVENT = "0193000c-0000-7000-8000-0000000000e4"


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    """The hub's end of the notices routes, as in the notices suite (`test_delivery.hub`)."""
    found = Hub()
    monkeypatch.setattr(delivery, "runtime", lambda _context: SimpleNamespace(client=found))
    return found


@pytest.fixture
def routed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The real hand-over (`delivery.hand`, `drivers.deliver`) on the runner's store, with only the guest and the
    session's VM stood in for, as `test_early_stop_hand_over.rig` does."""

    async def vm_running(_env: Any, _session: Any) -> Any:
        return SimpleNamespace(id="vm-00000001")

    monkeypatch.setattr(prompts_wake, "vm_running", vm_running)

    def use(deliverer: Locking) -> None:
        monkeypatch.setattr(delivery, "deliverer_for", lambda _context: deliverer)
        monkeypatch.setattr(drivers, "deliverer_for", lambda _context: deliverer)

    return use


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
        assert feature.name in {"WORK-THROUGH", "WORK-THROUGH-HANDOVER"}
        return applies and feature.name == "WORK-THROUGH"  # a guest without the hand-over's count

    monkeypatch.setattr(early_stop, "current_guest", current_guest)
    request: dict[str, Any] = {}
    asyncio.run(early_stop.amend(ctx, session(depth), request))
    assert ("early_stop_rule" in request) is expected
    assert early_stop.TURNS not in request
    if expected:
        assert request["early_stop_rule"] == RULE


@pytest.mark.parametrize("held", [True, False])
def test_a_guest_of_the_hand_over_gets_the_count_of_accepted_prompts_with_the_rule(
    monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """#2335 (Review 2 of #2310, finding 1): with the rule, a guest of `WORK-THROUGH-HANDOVER` gets the runner's count
    of the session's accepted prompts (`accepted_turns`), against which it checks the turn of a continuation; without a
    rule the start carries neither - no case, so no continuation."""
    ctx, _client = context(monkeypatch, RULE)
    if held:
        asyncio.run(early_stop.take(ctx, {early_stop.FIELD: hub_rule.VERSION}))

    async def current_guest(_pool: Any, _vm: str | None, _feature: Any) -> bool:
        return True

    @asynccontextmanager
    async def store(_pool: Any) -> AsyncIterator[Any]:
        yield "conn"

    async def turn_of(conn: Any, session_id: str) -> int:
        assert (conn, session_id) == ("conn", session().id)
        return 7

    monkeypatch.setattr(early_stop, "current_guest", current_guest)
    monkeypatch.setattr(early_stop, "store_session", store)
    monkeypatch.setattr(records, "turn_of", turn_of)
    request: dict[str, Any] = {}
    asyncio.run(early_stop.amend(ctx, session(), request))
    assert request == ({"early_stop_rule": RULE, "accepted_turns": 7} if held else {})


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    found = {item.name: item for item in request_amenders()}
    assert found["rules.early_stop"].amend is early_stop.amend
    assert found["rules.early_stop"].on_resume
    names = [item.name for item in session_request.AMENDERS]
    assert names.index("rules.early_stop") == names.index("rules.moved_target") - 1


# -- the hub's continuation -----------------------------------------------------------------------------------------


async def _at_turn(pool: AsyncConnectionPool[Any]) -> None:
    """The main session idle after the turn the case names (`records.turn_began`, as the journal counts it)."""
    async with pool.connection() as conn:
        await main_session(conn)
        assert await records.turn_began(conn, MAIN) == TURN
        await records.update(conn, MAIN, state="idle")


def test_a_continuation_is_handed_as_a_platform_notice_and_reported(store_dsn: str, hub: Hub, routed: Any) -> None:
    """A notice of the kind `early_stop` for a session idle at the turn it names is handed through the real hand-over
    with the hub's line after the platform's prefix (an instruction of the platform, not of a person), and reported
    `delivered` with its covers - what an older runner drops."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        routed(Locking(env))
        await _at_turn(pool)
        hub.listed += [{"notices": [EARLY_NOTICE]}]
        hub.posted += [{"state": "delivered"}]
        assert await delivery.run_once(notices_context()) == 1
        assert env.prompts == [(MAIN, PROMPT, TEXT)]
        assert env.speakers == [speaker.check(speaker.PLATFORM + LINE)]  # the line the guest got: the platform's
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT session_id::text, cause FROM runner.platform_prompt WHERE prompt_id = %s", (PROMPT,)
            )
            assert await cursor.fetchall() == [(MAIN, delivery.CAUSES["early_stop"])]

    _run(store_dsn, body)
    assert delivery.CAUSES["early_stop"] == "branch"
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    assert posts == [{"kind": "early_stop", "outcome": "delivered", "session_id": MAIN, "covers": [KEY]}]
    assert {"early_stop", "moved_target"} <= delivery.TURN_BOUND & delivery.REPORT_UNLISTED


@pytest.mark.parametrize("reason", ["newer_turn", "typed_turn", "waiting", "handed", "no_turn"])
def test_a_continuation_is_held_and_reported_with_its_reason(
    store_dsn: str, hub: Hub, routed: Any, reason: str
) -> None:
    """The continuation is reported `held` and never handed, and the case shows why: a newer turn of a person's prompt
    that ended again (`newer_turn`) or of text typed into the pane (`typed_turn`) - the session is idle, but at the next
    turn -, an instruction of a person waiting in the queue (`waiting`) or handed to the guest and not accepted yet
    (`handed`), or a notice that names no turn (`no_turn`, a case an older runner reported) while the session is at its
    turn. The hub stops listing it once it learns of the new turn."""

    async def body(pool: AsyncConnectionPool[Any]) -> None:
        env = Env(pool)
        deliverer = Locking(env)
        routed(deliverer)
        await _at_turn(pool)
        notice = EARLY_NOTICE
        async with pool.connection() as conn:
            if reason in ("newer_turn", "typed_turn"):
                if reason == "newer_turn":
                    await conn.execute(
                        "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
                        " VALUES (%s, %s, %s, 1, 'accepted')",
                        (EVENT, MAIN, TASK),
                    )
                assert await records.turn_began(conn, MAIN) == TURN + 1
            elif reason in ("waiting", "handed"):
                await conn.execute(
                    "INSERT INTO runner.prompt_delivery (event_id, session_id, task_id, scope_seq, state)"
                    " VALUES (%s, %s, %s, 1, %s)",
                    (EVENT, MAIN, TASK, "pending" if reason == "waiting" else "registered"),
                )
            else:
                notice = {key: value for key, value in EARLY_NOTICE.items() if key != "turn"}
        hub.listed += [{"notices": [notice]}]
        hub.posted += [{"state": "open"}]
        assert await delivery.run_once(notices_context()) == 1
        assert (env.prompts, deliverer.advanced, deliverer.resumed) == ([], [], [])
        # the reason: exactly that condition, nothing else, stands between the session and the hand-over
        context = notices_context()
        waits = await prompts_wake.instruction_waits(deliverer, MAIN, handed=True)
        assert waits is (reason in ("waiting", "handed"))
        moved = reason in ("newer_turn", "typed_turn")
        assert await delivery.at_turn(context, MAIN, TURN) is (reason == "no_turn")
        assert await delivery.at_turn(context, MAIN, TURN + 1) is moved

    _run(store_dsn, body)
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
