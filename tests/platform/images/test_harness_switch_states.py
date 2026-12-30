"""The topics on the process of a pull request in the states of the switches (ADR-2944; docs/platform/spec/05-runner.md
section 8): what each session reads of them never points to a topic that session cannot read, and never states the rule
of a switch that is off. Where a mechanism reads a form a topic states, the topic is compared with that mechanism.

Nine states stand for the 128 combinations: all switches off, all on, and each one off alone."""

from __future__ import annotations

import re

import pytest

from agent_cli import a38_review
from agent_guest import harness
from agent_hub.automerge import declared
from agent_hub.profiles import model
from agent_hub.records import lists
from tests.platform import harness_text

TOPICS = (
    "ci",
    "finish",
    "merge",
    "pull-requests",
    "reviews",
    "reviews-by-comment",
    "subagents",
    "tests",
)
"""The topics this file holds; `test_harness_reference.py` holds the pointers of every topic."""
STATES: dict[str, frozenset[str]] = {
    "all off": frozenset(),
    "all on": harness.RULE_SWITCHES,
    **{f"{name} off": harness.RULE_SWITCHES - {name} for name in sorted(harness.RULE_SWITCHES)},
}
WORDS: dict[str, tuple[str, ...]] = {
    "pull_records": (
        "review.verdict",
        "review_record",
        "review record",
        "is a record",
        "as a record",
        "stale_head",
        "not_core",
        "not_kept",
    ),
    "records_decide": ("no review comment", "the label `ci` starts nothing"),
    "pull_records_all_repositories": ("the organization does not list",),
    "finding_classes": ("merge_blocker", "merge blocker", "task_todo", "hint"),
    "task_todos": ("to-do", "task.todo_", "reopens"),
    "hub_self_merge": ("no auto-merge class is needed", "not_admin", "review 1 and green checks decide"),
    "pull_records_outside_hub": ("guard_sets_ready", "pr-guard.json"),
}
"""The words that belong to the rule of a switch: they stand in no text while it is off."""


def audiences() -> dict[str, harness.Audience]:
    """Every session a device can start: main session and subagent, without a profile and with each built-in one."""
    profiles = {"none": None} | {
        name: {**profile.as_json(), **model.applied(profile).as_json()} for name, profile in model.BUILTIN.items()
    }
    return {
        f"{kind} with the profile {name}": harness.Audience.of(depth, profile)
        for depth, kind in ((0, "main session"), (1, "subagent"))
        for name, profile in profiles.items()
    }


def read(texts: dict[str, str], switches: frozenset[str]) -> dict[str, dict[str, str]]:
    """What each session reads of `texts` (name: raw text), on one line each; an empty text is one it cannot read."""
    return {
        session: {name: " ".join(harness.selected(text, audience, switches).split()) for name, text in texts.items()}
        for session, audience in audiences().items()
    }


def strays(texts: dict[str, str]) -> set[tuple[str, str, str]]:
    """The words that stand in a text while their switch is off: the text, the state and the word."""
    return {
        (name, state, word)
        for state, switches in STATES.items()
        for found in read(texts, switches).values()
        for name, text in found.items()
        for switch, words in WORDS.items()
        if switch not in switches
        for word in words
        if word in text.lower()
    }


@pytest.fixture(scope="module")
def rules() -> harness.Rules:
    return harness.load_rules(str(harness_text.RULES))


@pytest.fixture(scope="module")
def topics(rules: harness.Rules) -> dict[str, str]:
    return {name: rules.topics[name].text for name in TOPICS}


@pytest.mark.parametrize("state", STATES)
def test_a_topic_a_text_names_can_be_read_by_the_same_session(rules: harness.Rules, state: str) -> None:
    texts = {
        "the core": rules.text,
        **{f"topic {name}": entry.text for name, entry in rules.topics.items()},
        **{f"entry {name}": entry.text for name, entry in rules.operations.items()},
    }
    named = set()
    for session, found in read(texts, STATES[state]).items():
        readable = {name.removeprefix("topic ") for name, text in found.items() if text and name.startswith("topic ")}
        for name, text in found.items():
            pointers = set(re.findall(r"topic `([a-z][a-z-]*)`", text))
            assert pointers <= readable, f"{name}, read by a {session}, {state}"
            named |= pointers
    assert set(TOPICS) - {"finish", "subagents"} <= named


def test_no_topic_states_the_rule_of_a_switch_that_is_off(topics: dict[str, str]) -> None:
    assert set(WORDS) == harness.RULE_SWITCHES
    assert strays(topics) == set()


@pytest.mark.parametrize("switch", sorted(WORDS))
def test_a_word_outside_its_block_is_reported_with_its_text_and_state(topics: dict[str, str], switch: str) -> None:
    """The counter-test: the same check finds each word of each switch once it stands outside a block."""
    for word in WORDS[switch]:
        text = topics["reviews-by-comment"] + f"\n- Then {word} holds.\n"
        found = strays({"reviews-by-comment": text})
        assert ("reviews-by-comment", f"{switch} off", word) in found
        assert ("reviews-by-comment", "all off", word) in found
        assert "all on" not in {state for _, state, _ in found}


@pytest.mark.parametrize("switch", sorted(WORDS))
def test_every_switch_changes_what_a_session_reads(topics: dict[str, str], switch: str) -> None:
    session = "main session with the profile none"
    on, off = (read(topics, STATES[state])[session] for state in ("all on", f"{switch} off"))
    assert on != off
    if switch in ("hub_self_merge", "pull_records_outside_hub"):
        assert on["merge"] != off["merge"]
        assert "## Into `develop` of a core repository" in on["merge"]
        assert "## Into `develop` of a core repository" in off["merge"]


SETTING = ("whether the hub waits for review 2", "a setting of the organization", "agent-platform repo merge-rule list")
"""What the entry of `github.merge` says of the setting when the hub merges (ADR-1153, amendment of 2026-12-26)."""
POINTER = "lets review 2 follow the merge (entry of `github.merge`)"
"""The sentence of the topic `merge` that sends a session to that entry."""
SECTION = '`docs/a38.md` of dfxswiss/agent, "which reviews ready and a merge need"'
"""The one place that says which reviews Ready and a merge need; every text on them names it."""


@pytest.mark.parametrize("state", STATES)
def test_the_setting_when_the_hub_merges_is_stated_only_while_the_hub_merges_by_itself(
    rules: harness.Rules, state: str
) -> None:
    """The setting acts only while `hub_self_merge` is on: a session that reads the entry of `github.merge` reads of it
    then and only then, and the topic `merge` points to the entry in the same states."""
    texts = {"entry": rules.operations["github.merge"].text, "topic": rules.topics["merge"].text}
    on = "hub_self_merge" in STATES[state]
    seen = {"entry": 0, "topic": 0}
    for session, found in read(texts, STATES[state]).items():
        entry, topic = found["entry"].lower(), found["topic"].lower()
        assert [words in entry for words in SETTING] == [on and bool(entry)] * len(SETTING), session
        assert (POINTER in topic) is (on and bool(topic)), session
        assert (SECTION in entry, SECTION in topic) == (on and bool(entry), on and bool(topic)), session
        seen["entry"] += bool(entry)
        seen["topic"] += bool(topic)
    assert all(seen.values()), seen


@pytest.mark.parametrize("state", STATES)
def test_the_topic_of_the_reviews_names_the_section_and_no_rule_of_the_switch(
    topics: dict[str, str], state: str
) -> None:
    """Every session reads the topic `reviews`, also while `hub_self_merge` is off and Review 2 never follows a merge:
    it names the section and leaves that rule to the block of the topic `merge`."""
    for session, found in read({"reviews": topics["reviews"]}, STATES[state]).items():
        text = found["reviews"].lower()
        assert SECTION in text, session
        assert "follow the merge" not in text, session


@pytest.mark.parametrize("state", STATES)
def test_a_block_that_goes_takes_its_blank_line_along(topics: dict[str, str], state: str) -> None:
    for audience in audiences().values():
        for name, raw in topics.items():
            text = harness.selected(raw, audience, STATES[state])
            assert re.search(r"[^\n]\n##+ |\n\n\n", text) is None, name


def test_a_topic_is_short_enough_to_be_read_at_once(topics: dict[str, str]) -> None:
    for name in topics:
        lines = (harness_text.RULES.parent / harness.TOPICS_DIR / f"{name}.md").read_text(encoding="utf-8").splitlines()
        assert len(lines) < 80, name
        assert [line for line in lines if len(line) > 120] == [], name


# -------------------------------------------------------------------------------- the forms a mechanism reads or writes


def test_the_topics_state_the_forms_of_the_mechanisms(topics: dict[str, str]) -> None:
    flat = {name: " ".join(text.split()) for name, text in topics.items()}
    assert declared.CONFIRMED_LINE.search("Auto-merge class confirmed: bugfix")
    assert "`Auto-merge class confirmed: <class>`" in flat["reviews-by-comment"]
    for klass in ("bugfix", "feature_off"):
        assert klass in lists.AUTOMERGE_CLASSES
        assert f"`Auto-merge class: {klass}`" in flat["merge"]


@pytest.mark.parametrize("kind", ["first", "second"])
def test_the_titles_of_a_review_comment_are_those_the_guard_reads(topics: dict[str, str], kind: str) -> None:
    flat = " ".join(topics["reviews-by-comment"].split())
    english, german = {"first": ("First", "Erster"), "second": ("Second", "Zweiter")}[kind]
    titles = [f"{english} review with <model>", f"{german} Review mit <model>"]
    assert f"`{titles[0]}` and `{titles[1]}`" in flat
    first, second = (title.replace("<model>", "Example 1") for title in titles)
    lines = ["EN:", first, "Summary.", "DE:", second, "Zusammenfassung."]
    assert a38_review._stated_title_model(lines, kind) == "Example 1"


def test_the_classes_and_harms_are_those_a_record_takes(topics: dict[str, str]) -> None:
    part = topics["reviews"].split("## Classes of a finding")[1]
    for name in (*lists.FINDING_CLASSES, *lists.HARMS):
        assert f"- `{name}`" in part or f", `{name}`:" in part, name
