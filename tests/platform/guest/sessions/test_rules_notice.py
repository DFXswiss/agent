"""U-GST-rules-notice: a conversation that began under other session rules gets the current ones (ADR-3132,
``agent_guest.rules_notice``).

Claude Code keeps the system prompt of a conversation and ignores a new one on ``--resume``. These tests fail without
the hand-over: the rules of the current start reach the conversation once per change, in parts that fit the context of a
hook together with every other text, and again after a compaction.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import codex_stdio, harness, relay, rules_notice, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.prompts import PromptRegistry
from agent_guest.schema import SchemaSet
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.hooks.conftest import HookClient, tool_body
from tests.platform.guest.sessions.conftest import RESUME, RULES, SESSION, request
from tests.platform.guest.sessions.test_codex_lifecycle import (
    FOLLOW_UP,
    codex_request,
    enable,
    records,
    state_of,
    wait_for,
)
from tests.platform.guest.sessions.test_codex_session_kinds import THREAD, ThreadLauncher
from tests.platform.guest.sessions.test_codex_session_kinds import turns as sent_turns
from tests.platform.guest.sessions.test_notice import NOTE, context_of, restore_request, stage, told_facts

WHOLE = f"{harness.NOTICE_PREFIX}{rules_notice.REPLACE_SENTENCE}\n\n"


def long_rules(size: int = 20_000) -> str:
    """Rules of about ``size`` bytes: sections of different lengths, one longer than a part."""
    text = "# agent.dfx.swiss session rules\n\nNew preamble.\n\n## Long\n\n" + "- a long rule\n" * 500
    number = 0
    while len(text) < size:
        number += 1
        text += f"\n## Section {number}\n\n" + f"Rule {number} says what holds.\n" * (5 + number % 7 * 10)
    return text


def resumed(**changes: Any) -> dict[str, Any]:
    body = request(resume_claude_session_id=RESUME, **changes)
    body.pop("initial_prompt")
    return body


def write_rules(paths: sessions.Paths, text: str) -> None:
    Path(paths.rules_file).write_text(text, encoding="utf-8")


def resume(manager: sessions.SessionManager, **changes: Any) -> None:
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    manager.create(resumed(**changes))


def told(manager: sessions.SessionManager) -> list[str]:
    """Every notice until none is pending."""
    found: list[str] = []
    while (text := manager.take_notice(SESSION)) is not None:
        found.append(text)
        assert len(found) < 50
    return found


def state(manager: sessions.SessionManager) -> dict[str, Any]:
    found = manager._meta(SESSION)[rules_notice.KEY]
    assert isinstance(found, dict)
    return found


# -- when the rules go out -------------------------------------------------------------------------------------------


def test_a_resume_after_a_change_hands_the_rules_over_once(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    assert told(manager) == []
    resume(manager)
    assert told(manager) == []  # the same rules
    write_rules(session_paths, "# New rules\n\nDo it so.\n")
    resume(manager)
    assert told(manager) == [f"{WHOLE}# New rules\n\nDo it so."]
    resume(manager)
    assert told(manager) == []
    # back to the rules of the system prompt: the conversation was told others last
    write_rules(session_paths, RULES)
    resume(manager)
    assert told(manager) == [WHOLE + RULES.strip()]


def test_the_rules_are_those_of_the_role_and_the_switches(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    """A change the session does not read tells nothing; a switch that changes what it reads does."""
    manager.create(request())
    unread = "<!-- for: subagent -->\nOnly for a subagent.\n<!-- for end -->\n"
    switched = "<!-- switch: task_todos -->\nThe list.\n<!-- switch end -->\n"
    write_rules(session_paths, RULES + unread + switched)
    resume(manager)
    assert told(manager) == []
    resume(manager, harness={**request()["harness"], "rule_switches": ["task_todos"]})
    assert told(manager) == [f"{WHOLE}{RULES}The list."]


def test_a_restore_and_an_old_meta_file_know_no_rules(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    stage(control_client)
    manager.create(restore_request())
    [text] = told(manager)
    assert text.startswith(f"{harness.NOTICE_PREFIX}{NOTE}\n\n{harness.FACTS_HEADING}\n")
    assert text.endswith(f"\n\n{WHOLE}{RULES.strip()}")
    resume(manager)
    assert told(manager) == []
    old = manager._meta(SESSION)
    del old[rules_notice.KEY]
    manager._write_meta(SESSION, old)
    resume(manager)
    assert told(manager) == [WHOLE + RULES.strip()]


# -- parts and bounds ------------------------------------------------------------------------------------------------


def test_the_parts_are_the_whole_text_and_fit_with_every_other_text(
    manager: sessions.SessionManager, session_paths: sessions.Paths, schemas: SchemaSet
) -> None:
    """``test_notice`` sums the other texts of one answer with ``NOTICE_CHARS``; no part is longer."""
    rules = long_rules(rules_notice.CORE_BYTES - 1000)
    assert len(rules.encode()) <= rules_notice.CORE_BYTES
    manager.create(request())
    write_rules(session_paths, rules)
    resume(manager, harness={"context_markdown": "- Task: renamed"})
    facts, *parts = told(manager)
    assert facts.startswith(harness.NOTICE_PREFIX + sessions.RESUMED_SENTENCE)  # the first part did not fit beside it
    assert rules_notice.REPLACE_SENTENCE not in facts
    stored = state(manager)["parts"]
    count = len(parts)
    assert "".join(stored) == rules
    assert count == len(stored) > 4
    assert parts[0].startswith(f"{harness.NOTICE_PREFIX}{rules_notice.REPLACE_SENTENCE} This is part 1 of {count}; the")
    for number, (text, body) in enumerate(zip(parts, stored, strict=True), start=1):
        assert len(text) <= harness.NOTICE_CHARS
        assert f"part {number} of {count}" in text.split("\n", 1)[0]
        assert text.endswith("\n\n" + body.strip())
        assert schemas.errors("mcp/objects.json#/$defs/session_notice", text) == []
    # a part ends where a section ends, unless the section is longer than a part
    starts = [body.lstrip("\n").split("\n", 1)[0] for body in stored]
    assert len([line for line in starts if line.startswith("## Section")]) >= count - 2


def test_the_rules_wait_for_the_last_notice_of_long_facts(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    lines = [f"- fact {number}: " + "f" * 1800 for number in range(3)]
    manager.create(request())
    write_rules(session_paths, "# New rules\n\nDo it so.\n")
    resume(manager, harness={"context_markdown": "\n".join(lines)})
    texts = told(manager)
    assert harness.FOLLOWS_SENTENCE in texts[0]
    assert [rules_notice.REPLACE_SENTENCE in text for text in texts] == [False] * (len(texts) - 1) + [True]
    assert told_facts(texts) == lines
    assert texts[-1].endswith(f"\n\n{WHOLE}# New rules\n\nDo it so.")
    # in front of a prompt all of it goes at once
    write_rules(session_paths, RULES)
    resume(manager, harness={"context_markdown": "\n".join(line.upper() for line in lines)})
    text = manager.take_notice(SESSION, room=60_000)
    assert text is not None
    assert text.endswith(WHOLE + RULES.strip())
    assert text.count("F" * 1800) == 3
    assert told(manager) == []


def test_a_line_longer_than_a_part_is_cut_and_a_fenced_hash_is_no_section() -> None:
    text = "x" * 12_000 + "\n```\n# a comment\n```\n## Two\nlast\n"
    keys = rules_notice.keys({}, text, start="replaced")[rules_notice.KEY]
    assert "".join(keys["parts"]) == text
    assert max(len(part) for part in keys["parts"]) < harness.NOTICE_CHARS
    assert list(keys["current"]) == ["", "## Two"]


def test_nothing_is_known_before_the_last_part_and_a_resume_goes_on(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    write_rules(session_paths, long_rules())
    resume(manager)
    first = manager.take_notice(SESSION)
    assert first is not None
    assert state(manager)["known"] == rules_notice.digests(RULES)
    resume(manager)
    rest = told(manager)
    assert "part 2 of" in rest[0]
    assert state(manager)["known"] == rules_notice.digests(long_rules())
    # other rules before the last part: they start with their own first part
    write_rules(session_paths, long_rules() + "\n## Added\n\nMore.\n")
    resume(manager)
    manager.take_notice(SESSION)
    write_rules(session_paths, long_rules(15_000))
    resume(manager)
    assert "part 1 of" in told(manager)[0]


def test_rules_above_the_limit_are_only_named(manager: sessions.SessionManager, session_paths: sessions.Paths) -> None:
    before = long_rules(rules_notice.CORE_BYTES + 5000)
    write_rules(session_paths, before)
    manager.create(request())
    write_rules(session_paths, before.replace("Rule 3 says", "Rule 3 means") + "\n## Added\n\nMore.\n")
    resume(manager)
    [text] = told(manager)
    sentence = harness.NOTICE_PREFIX + rules_notice.OUTDATED_SENTENCE
    assert text == f"{sentence}\n\n{rules_notice.CHANGED_HEADING}\n- Section 3\n- Added"
    assert state(manager)["parts"] == []
    # nothing known: no section can be named; and so many that they do not fit are not named either
    meta = manager._meta(SESSION)
    del meta[rules_notice.KEY]
    manager._write_meta(SESSION, meta)
    resume(manager)
    assert told(manager) == [sentence]
    write_rules(session_paths, "".join(f"## {number} {'h' * 90}\n\n{'r' * 400}\n" for number in range(60)))
    resume(manager)
    assert told(manager) == [sentence]


# -- compaction ------------------------------------------------------------------------------------------------------


def test_after_a_compaction_a_conversation_on_an_old_prompt_gets_the_rules_again(
    manager: sessions.SessionManager, session_paths: sessions.Paths, context: ControlContext
) -> None:
    def compact(*, finished: bool = True) -> None:
        """What the hooks ``PreCompact`` and, after a finished compaction, ``PostCompact`` call."""
        assert turns.compaction(context, {"session_id": SESSION, "open": True}) == {}
        turns.close(context, SESSION)  # an accepted prompt or the end of a turn closes the window as well
        if finished:
            assert turns.compaction(context, {"session_id": SESSION, "open": False}) == {}

    manager.create(request())
    compact()
    assert told(manager) == []  # the system prompt holds the current rules
    rules = long_rules()
    write_rules(session_paths, rules)
    resume(manager)
    count = len(told(manager))
    compact(finished=False)
    assert told(manager) == []
    compact()
    resume(manager)  # a pause before the next answer loses nothing
    assert len(told(manager)) == count
    manager.compacted(SESSION)
    manager.take_notice(SESSION)
    manager.compacted(SESSION)  # in the middle of the parts
    assert len(told(manager)) == count
    # the rules of the system prompt hold again, and the others are gone with the compaction
    write_rules(session_paths, RULES)
    resume(manager)
    manager.compacted(SESSION)
    assert told(manager) == []
    resume(manager)
    assert told(manager) == []
    manager.compacted("01a1ee56-5e00-7003-8f1b-340691d99f99")  # an unknown session


# -- the hook answer and the second program ---------------------------------------------------------------------------


def test_consecutive_hook_answers_carry_the_parts(
    manager: sessions.SessionManager, session_paths: sessions.Paths, session: object, api_port: int
) -> None:
    write_rules(session_paths, long_rules())
    meta = {**manager._meta(SESSION), **rules_notice.keys({}, long_rules(), start="replaced")}
    manager._write_meta(SESSION, meta)
    hooks = HookClient(api_port)
    count = len(meta[rules_notice.KEY]["parts"])
    for number in range(1, count + 1):
        event = "PreToolUse" if number % 2 else "PostToolUse"
        text = context_of(hooks.post(event, tool_body(event, "Grep", {"pattern": "x"})).json())
        assert text is not None
        assert f"part {number} of {count}" in text
    assert context_of(hooks.post("PreToolUse", tool_body("PreToolUse", "Grep", {"pattern": "x"})).json()) is None


def test_the_second_program_gets_all_rules_in_front_of_a_prompt_they_fit(
    manager: sessions.SessionManager,
    session_paths: sessions.Paths,
    context: ControlContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relay, "relay_upstream", lambda: True)
    rules = long_rules(rules_notice.CORE_BYTES - 1000)
    write_rules(session_paths, rules)
    launcher = ThreadLauncher()
    enable(manager, launcher)  # type: ignore[arg-type]
    body = codex_request(resume_claude_session_id=THREAD)
    long_prompt = "p" * (codex_stdio.MAX_PROMPT - 10_000)
    body["initial_prompt"]["text"] = long_prompt
    manager.create(body)
    assert manager.start(SESSION) is True
    wait_for(lambda: len(records(context, "session.output")) == 1)
    wait_for(lambda: state_of(context) == "idle")
    PromptRegistry(context.journal, context.state).register(SESSION, FOLLOW_UP, "Next.", None)
    assert manager.submit_codex(SESSION, FOLLOW_UP, "Next.") is True
    wait_for(lambda: len(records(context, "session.output")) == 2)
    first, second = sent_turns(launcher)
    # the facts with the first prompt, the rules with the first one they fit in front of
    assert sessions.CONTINUED_SENTENCE in first
    assert rules_notice.REPLACE_SENTENCE not in first
    assert first.endswith(long_prompt)
    assert second == f"{WHOLE}{rules.strip()}\n\nNext."
    assert state(manager)["known"] == rules_notice.digests(rules)
    manager.stop(SESSION)


def test_the_meta_file_of_an_unchanged_session_stays_small(manager: sessions.SessionManager) -> None:
    manager.create(request())
    assert set(state(manager)) == {"prompt", "known"}
    assert len(json.dumps(state(manager))) < 200
