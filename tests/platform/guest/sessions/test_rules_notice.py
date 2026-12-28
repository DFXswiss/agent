"""U-GST-rules-notice: a conversation that began under other session rules gets the current ones (ADR-3132,
``agent_guest.rules_notice``).

Claude Code keeps the system prompt of a conversation and ignores a new one on ``--resume``. These tests fail without
the hand-over: the rules of the current start reach the conversation once per change, in parts that fit the context of a
hook together with every other text, and again after a compaction.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_guest import harness, hooks, relay, rules_notice, sessions
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.hook_addons import notice
from agent_guest.prompts import PromptRegistry
from agent_guest.schema import SchemaSet
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.hooks.conftest import HookClient, tool_body
from tests.platform.guest.sessions.conftest import RESUME, RULES, SESSION, request
from tests.platform.guest.sessions.test_codex_lifecycle import (
    FOLLOW_UP,
    codex_request,
    records,
    state_of,
    wait_for,
)
from tests.platform.guest.sessions.test_codex_session_kinds import THREAD, ThreadLauncher, enable, had_a_turn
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


def next_part(hooks: HookClient, event: str = "PostToolUse") -> str:
    """The part a hook answer carries; until the one before it is confirmed, answers carry none."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        text = context_of(hooks.post(event, tool_body(event, "Grep", {"pattern": "x"})).json())
        if text is not None:
            return text
        time.sleep(0.01)
    pytest.fail("no part within 20 seconds")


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


def test_the_operation_types_and_the_index_of_the_topics_are_part_of_the_rules(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    """A new session reads them after the rules, so a resumed one gets them too, also when nothing else changed."""
    root = Path(session_paths.rules_file).parent
    topic, entry = root / harness.TOPICS_DIR / "tests.md", root / harness.OPERATIONS_DIR / "test.run.md"
    topic.write_text("<!-- when: before you run a test -->\nTest it.\n", encoding="utf-8")
    manager.create(request())
    resume(manager)
    assert told(manager) == []
    # the index alone: another moment to read the topic
    topic.write_text("<!-- when: before you run or write a test -->\nTest it.\n", encoding="utf-8")
    resume(manager)
    listed = [*harness.TOPICS_LINES, "", "- `tests`: before you run or write a test"]
    index = "\n".join([harness.TOPICS_HEADING, "", *listed])
    assert told(manager) == [f"{WHOLE}{RULES}\n{index}"]
    # the text of a topic is read on demand: nothing to hand over
    topic.write_text("<!-- when: before you run or write a test -->\nTest it well.\n", encoding="utf-8")
    resume(manager)
    assert told(manager) == []
    entry.write_text("<!-- when: to run tests -->\nRun them.\n", encoding="utf-8")
    resume(manager)
    explained = harness.OPERATIONS_LINE.format(area="test", name="run")
    types = "\n".join([harness.OPERATIONS_HEADING, "", explained, *harness.OPERATIONS_LINES, "", "`test`: run"])
    assert told(manager) == [f"{WHOLE}{RULES}\n{types}\n\n{index}"]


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
    assert list(keys["current"]) == ["", "## Two", rules_notice.ORDER]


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


@pytest.mark.parametrize("delivered", [True, False])
@pytest.mark.parametrize("between", [False, True])
def test_a_change_taken_back_in_the_middle_of_the_parts_hands_the_old_rules_over(
    manager: sessions.SessionManager, session_paths: sessions.Paths, delivered: bool, between: bool
) -> None:
    """The conversation holds a first part that says the new rules replace its rules, so silence would leave it with a
    piece of them. The same with other new rules in between, and when nobody confirmed the first part."""
    manager.create(request())
    write_rules(session_paths, long_rules())
    resume(manager)
    text, mark = manager.hand_notice(SESSION)
    assert text is not None
    assert mark is not None
    if delivered:
        manager.notice_told(SESSION, mark)
    if between:
        write_rules(session_paths, long_rules(15_000))
        resume(manager)
    write_rules(session_paths, RULES)
    resume(manager)
    assert told(manager) == [WHOLE + RULES.strip()]
    assert state(manager)["known"] == rules_notice.digests(RULES)
    resume(manager)
    assert told(manager) == []


def test_an_unconfirmed_part_counts_as_begun_after_a_pause_as_well(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    """The first part went out, its confirmation got lost, and the session paused before the old rules came back."""
    manager.create(request())
    write_rules(session_paths, long_rules())
    resume(manager)
    assert manager.hand_notice(SESSION)[1] is not None
    resume(manager)
    write_rules(session_paths, RULES)
    resume(manager)
    assert told(manager) == [WHOLE + RULES.strip()]


def test_a_section_that_only_moved_is_a_change(manager: sessions.SessionManager, session_paths: sessions.Paths) -> None:
    write_rules(session_paths, "# Rules\n\n## One\n\nFirst.\n\n## Two\n\nSecond.\n")
    manager.create(request())
    moved = "# Rules\n\n## Two\n\nSecond.\n\n## One\n\nFirst.\n"
    write_rules(session_paths, moved)
    resume(manager)
    assert told(manager) == [WHOLE + moved.strip()]


# -- delivery --------------------------------------------------------------------------------------------------------


def test_a_part_waits_for_its_confirmation_and_goes_out_again_without_one(
    manager: sessions.SessionManager, session_paths: sessions.Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    manager.create(request())
    write_rules(session_paths, long_rules())
    resume(manager)
    first, lost = manager.hand_notice(SESSION)
    assert first is not None
    assert lost is not None
    now[0] += rules_notice.OUT_SECONDS - 1
    assert manager.hand_notice(SESSION) == (None, None)  # a parallel hook gets no later part before it
    now[0] += 1
    again, mark = manager.hand_notice(SESSION)
    assert again == first
    assert mark not in (None, lost)
    manager.notice_told(SESSION, lost)  # too late: this confirms nothing
    assert manager.hand_notice(SESSION) == (None, None)
    assert mark is not None
    manager.notice_told(SESSION, mark)
    second, late = manager.hand_notice(SESSION)
    assert second is not None
    assert "part 2 of" in second
    # a compaction while a part is out: its confirmation must not skip the first part
    manager.compacted(SESSION)
    assert late is not None
    manager.notice_told(SESSION, late)
    assert told(manager)[0] == first
    manager.notice_told("01a1ee56-5e00-7003-8f1b-340691d99f99", late)  # an unknown session


def test_parallel_hooks_get_every_part_once_and_in_order(
    manager: sessions.SessionManager, session_paths: sessions.Paths
) -> None:
    manager.create(request())
    write_rules(session_paths, long_rules())
    resume(manager)
    count = len(state(manager)["parts"])
    found: list[str] = []

    def hook(_: int) -> None:
        text, mark = manager.hand_notice(SESSION)
        if text is not None and mark is not None:
            found.append(text)  # one part is out at a time, so this is the order of the answers
            manager.notice_told(SESSION, mark)

    with ThreadPoolExecutor(8) as pool:
        for _ in range(count):
            list(pool.map(hook, range(16)))
    assert [f"part {number} of {count}" in text for number, text in enumerate(found, start=1)] == [True] * count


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
        assert f"part {number} of {count}" in next_part(hooks, "PreToolUse" if number % 2 else "PostToolUse")
    wait_for(lambda: state(manager)["next"] is None)
    assert context_of(hooks.post("PreToolUse", tool_body("PreToolUse", "Grep", {"pattern": "x"})).json()) is None


def test_an_answer_that_never_reached_claude_code_loses_no_part(
    manager: sessions.SessionManager,
    session: object,
    api_port: int,
    api_client: ApiClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer does not carry the text (here: it breaks the contract), so the part is not confirmed."""
    meta = {**manager._meta(SESSION), **rules_notice.keys({}, long_rules(), start="replaced")}
    manager._write_meta(SESSION, meta)
    hooks = HookClient(api_port)
    body = tool_body("PostToolUse", "Grep", {"pattern": "x"})
    errors = SchemaSet.errors
    broken = "mcp/hooks/PostToolUse.response.json"

    def fails(self: SchemaSet, ref: str, value: object) -> list[Any]:
        return ["x"] if ref == broken else errors(self, ref, value)

    monkeypatch.setattr(SchemaSet, "errors", fails)
    assert context_of(hooks.post("PostToolUse", body).json()) is None
    monkeypatch.setattr(SchemaSet, "errors", errors)
    kept = rules_notice.OUT_SECONDS
    monkeypatch.setattr(rules_notice, "OUT_SECONDS", 0.0)
    assert "part 1 of" in next_part(hooks)
    monkeypatch.setattr(rules_notice, "OUT_SECONDS", kept)
    assert "part 2 of" in next_part(hooks)
    for args in ({"session_id": SESSION}, {"session_id": SESSION, "mark": 1}, {"mark": "x"}):
        with pytest.raises(ApiSockError):
            api_client.call("session.notice_told", args)


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_an_answer_that_left_too_late_confirms_no_part(
    manager: sessions.SessionManager, session: object, api_port: int, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """Claude Code went on without an answer this late, so the part it carries counts as not told and comes again. It
    is asked for at the manager: a late ``PreToolUse`` ends the session (ADR-064 section 2), whose hooks get no text."""
    meta = {**manager._meta(SESSION), **rules_notice.keys({}, long_rules(), start="replaced")}
    manager._write_meta(SESSION, meta)
    monkeypatch.setattr(hooks, "HOOK_TIMEOUT_SECONDS", hooks.LATE_MARGIN_SECONDS)  # every answer counts as late
    HookClient(api_port).post(event, tool_body(event, "Grep", {"pattern": "x"}))
    time.sleep(5 * notice.TOLD_SECONDS)  # a confirmation would follow the answer within this time
    assert state(manager)["next"] == 0
    assert state(manager)["out"] is not None  # the answer carried the part
    monkeypatch.setattr(rules_notice, "OUT_SECONDS", 0.0)
    text, _ = manager.hand_notice(SESSION)
    assert text is not None
    assert "part 1 of" in text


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
    enable(manager, launcher)
    body = codex_request(resume_claude_session_id=THREAD)
    # room for the rules in front of a short prompt, counted at six bytes each, and not in front of a long one
    monkeypatch.setattr(sessions, "MAX_PROMPT", 6 * rules_notice.CORE_BYTES + 12_000)
    long_prompt = "p" * 40_000
    body["initial_prompt"]["text"] = long_prompt
    manager.create(body)
    had_a_turn(launcher.home, THREAD)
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
    assert len(json.dumps(state(manager))) < 250
