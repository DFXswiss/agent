"""#2194, Review 2 at 60f3a92: the piped programs' worker reads the hub's text rules as the first program's hooks do
(`agent_guest.turn_rules`). It accepts its prompts and ends its turns itself, so before this change it set no scope for
a person's instruction and read no final text: a session of the second program never reported an early stop or a
moved target branch.

Every case runs real piped turns over the deterministic app-server of `test_codex_lifecycle.py` (no provider, no
executable): the session is created with the hub's rules, its prompts are registered and queued as the runner hands
them, and each `session.state idle` record names only the rule's version and the kind, never the text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_guest import early_stop, relay, sessions
from agent_guest.control import ControlContext
from agent_guest.prompts import PromptRegistry
from agent_hub.earlystop import rule as hub_rule
from agent_hub.movedtarget import rule as moved_rule
from tests.platform.guest.sessions.conftest import SESSION
from tests.platform.guest.sessions.test_codex_lifecycle import (
    SPEAKER,
    FakeLauncher,
    FakeTransport,
    FakeUnitProcess,
    codex_request,
    enable,
    records,
    state_of,
    wait_for,
)

RULE = json.loads(json.dumps(hub_rule.RULE))
MOVED = json.loads(json.dumps(moved_rule.RULE))
PLATFORM = "agent.dfx.swiss instruction from: the platform (not a person): the platform continues the work."
FIRST = "01a26250-0000-7000-8000-0000000002a1"
QUESTION = "The fix is pushed. Shall I also update the docs?"
EXCUSE = "The change is merged with develop. develop has moved again, merged, not tested."
PROMPTS = iter(f"01a26250-0000-7000-8000-{index:012d}" for index in range(700, 800))


@pytest.fixture(autouse=True)
def relay_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "relay_upstream", lambda: True)


class Turns(FakeTransport):
    """The deterministic app-server whose turns answer the given final texts in order; None fails the turn."""

    def __init__(self, texts: list[str | None], listed: Any) -> None:
        super().__init__(listed=listed)
        self.texts = texts

    def write(self, data: bytes) -> None:
        request = json.loads(data)
        if request.get("method") != "turn/start":
            super().write(data)
            return
        self.requests.append(request)
        self.turn += 1
        turn_id = f"turn-{self.turn}"
        text = self.texts.pop(0)
        answers: list[dict[str, Any]] = [{"id": request["id"], "result": {"turn": {"id": turn_id}}}]
        if text is not None:
            delta = {"threadId": "thread-1", "turnId": turn_id, "delta": text}
            answers.append({"method": "item/agentMessage/delta", "params": delta})
        status = "completed" if text is not None else "failed"
        turn = {"threadId": "thread-1", "turn": {"id": turn_id, "status": status}}
        answers.append({"method": "turn/completed", "params": turn})
        with self.condition:
            self.messages.extend((json.dumps(answer) + "\n").encode() for answer in answers)
            self.condition.notify_all()


@dataclass
class TurnsLauncher(FakeLauncher):
    """The fake unit runner of `test_codex_lifecycle.py` with an app-server of `Turns`."""

    texts: list[str | None] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], env: Mapping[str, str]) -> FakeUnitProcess:
        self.calls.append((list(argv), dict(env)))
        transport = Turns(self.texts, self.listed if self.lists else None)
        self.process = FakeUnitProcess(transport)
        return self.process


def started(
    manager: sessions.SessionManager,
    texts: list[str | None],
    instruction: str,
    *,
    moved: object = None,
    early: bool = True,
) -> TurnsLauncher:
    """A main session of the second program started with the hub's early-stop rule (without it when not `early`: the
    switch `work_through` off) and `moved`, the moved-target rule, and a person's first instruction; its turns answer
    `texts` in order."""
    launcher = TurnsLauncher(texts=texts)
    enable(manager, launcher)
    first = {"prompt_id": FIRST, "text": instruction, "speaker": SPEAKER}
    rules: dict[str, Any] = {"early_stop_rule": RULE} if early else {}
    if moved is not None:
        rules["moved_target_rule"] = moved
    manager.create(codex_request(initial_prompt=first, **rules))
    assert manager.start(SESSION) is True
    return launcher


ANSWERED = {"state": "idle", "early_stop_checked": hub_rule.VERSION, "early_stop_scope": "only"}
"""The record of a checked turn whose last instruction of a person asked only for an answer (ADR-4681 section 7)."""


def idles(context: ControlContext) -> list[dict[str, Any]]:
    """The `session.state idle` records of the session, without their time and thread."""
    found = [body for body in records(context, "session.state") if body.get("state") == "idle"]
    return [{key: value for key, value in body.items() if key not in ("at", "claude_session_id")} for body in found]


def prompted(manager: sessions.SessionManager, context: ControlContext, text: str, speaker: str | None) -> None:
    """A prompt as the runner hands it: registered with its sender line, then queued for the worker."""
    prompt_id = next(PROMPTS)
    PromptRegistry(context.journal, context.state).register(SESSION, prompt_id, text, speaker)
    assert manager.submit_codex(SESSION, prompt_id, text) is True


def test_a_piped_turn_names_the_early_stop_by_rule_and_kind_and_keeps_the_persons_scope(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """A person's work instruction, a final question: the idle record names the early stop. A continuation of the
    platform keeps the person's scope, so its announced next step is one as well; a person's question asks only for
    an answer, so the same question after it is none."""
    texts: list[str | None] = [QUESTION, "I will continue once the checks are green.", QUESTION]
    started(manager, texts, "Fix the bug and open a pull request.")
    wait_for(lambda: len(idles(context)) == 1)
    assert idles(context) == [{"state": "idle", "early_stop": {"rule": hub_rule.VERSION, "cause": "question"}}]
    prompted(manager, context, "Go on.", PLATFORM)
    wait_for(lambda: len(idles(context)) == 2)
    assert idles(context)[-1] == {"state": "idle", "early_stop": {"rule": hub_rule.VERSION, "cause": "announced"}}
    prompted(manager, context, "What is the state?", SPEAKER)
    wait_for(lambda: len(idles(context)) == 3)
    # the rule was applied and found nothing: the turn is proven checked (#4681)
    assert idles(context)[-1] == ANSWERED
    manager.stop(SESSION)


def test_a_checked_piped_turn_of_an_unknown_scope_names_none(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    started(manager, [QUESTION, "All tests pass and both reviews are posted."], "Just explain the failure.")
    wait_for(lambda: len(idles(context)) == 1)
    with context.journal.transaction() as db:
        early_stop.forget(db, SESSION)
    prompted(manager, context, "Go on.", PLATFORM)
    wait_for(lambda: len(idles(context)) == 2)
    assert idles(context)[-1] == {"state": "idle", "early_stop_checked": hub_rule.VERSION}
    manager.stop(SESSION)


def test_a_piped_turn_after_an_answer_only_instruction_is_never_an_early_stop(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    started(manager, [QUESTION], "Just explain the failure.")
    wait_for(lambda: len(idles(context)) == 1)
    assert idles(context) == [ANSWERED]
    manager.stop(SESSION)


def test_a_failed_piped_turn_is_never_an_early_stop(manager: sessions.SessionManager, context: ControlContext) -> None:
    """A turn the program failed has no final text the rules read: the idle record names its error class alone."""
    started(manager, [None], "Fix the bug and open a pull request.")
    wait_for(lambda: state_of(context) == "idle")
    assert idles(context) == [{"state": "idle", "stop_error": "unknown"}]
    manager.stop(SESSION)


def test_a_piped_turn_that_matches_the_moved_target_rule_gets_that_answer_alone(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    started(manager, [EXCUSE + " Shall I wait?"], "Fix it.", moved=MOVED)
    wait_for(lambda: len(idles(context)) == 1)
    assert idles(context) == [{"state": "idle", "moved_target": moved_rule.VERSION}]
    manager.stop(SESSION)


def test_with_the_switch_off_a_piped_turn_ends_as_before_also_for_the_moved_target_rule(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """The switch `work_through` off (or an older hub or runner): the start carries no early-stop rule, so the piped
    path reads no final text at all - a text the moved-target rule would match gets no answer, as before #2194."""
    started(manager, [EXCUSE + " Shall I wait?", QUESTION], "Fix it.", moved=MOVED, early=False)
    wait_for(lambda: len(idles(context)) == 1)
    prompted(manager, context, "Fix the bug and open a pull request.", SPEAKER)
    wait_for(lambda: len(idles(context)) == 2)
    assert idles(context) == [{"state": "idle"}, {"state": "idle"}]
    manager.stop(SESSION)
