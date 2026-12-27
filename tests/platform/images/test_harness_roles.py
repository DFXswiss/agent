"""What each session reads of the topics and entries that bound a stacked pull request, the request of a merge and an
open step (ADR-2944; docs/platform/spec/05-runner.md section 8): every built-in rights profile, as main session and as
subagent. A ban a role needs must not stand in a block or a topic only another role reads, and no text gives a role a
step the hub refuses it. The states are all switches off, all on, each one on alone and each one off alone."""

from __future__ import annotations

import re

import pytest

from agent_guest import harness
from agent_hub.operations import types
from agent_hub.profiles import model
from tests.platform import harness_text

PROFILES = {
    "none": None,
    **{name: {**found.as_json(), **model.applied(found).as_json()} for name, found in model.BUILTIN.items()},
}
SESSIONS = {(depth, name): harness.Audience.of(depth, found) for depth in (0, 1) for name, found in PROFILES.items()}
STATES = [
    frozenset(),
    harness.RULE_SWITCHES,
    *(frozenset({name}) for name in sorted(harness.RULE_SWITCHES)),
    *(harness.RULE_SWITCHES - {name} for name in sorted(harness.RULE_SWITCHES)),
]
STACKED = (
    "A pull request stacked on another one (`Depends on`) gets no review, Ready or merge before that one is merged and"
    " the branch brought over; answer a platform job that asks for one earlier with the stack and what it waits for."
)
ACTS = ("review.verdict", "github.update_pull_request", "github.merge")
"""The operations that give a review, set Ready and ask for a merge."""
ASKED = "Request `github.merge` only when the task's instructions ask for the merge"
WINS = (
    '"Draft only", "no merge", "Ready only", a person\'s hold and an opt-out win over every state that would allow a'
    " merge."
)
UNASKED = (
    "The state `not_eligible` asks for no merge: without such an instruction name the merge as a point for a person."
)
"""What a session does with a finished pull request the hub leaves waiting, only where the hub does not merge every
finished one: no state asks for a merge, only an instruction (docs/pull-request-lifecycle.md)."""
STEP = "person.request"
NAMES_A_STEP = re.compile(r"person\.request|\bopen[- ]steps?\b", re.IGNORECASE)
OTHERS_STEP = re.compile(
    r"\b[Tt]he main session records\b|\brecord no open step\b|\bnever a message to a person\b"
    r"|\bnames an open step, a subagent reports the point to its main agent\b"
)
"""What a sentence a subagent reads says when it names an open step: whose it is, or that the subagent records none."""
ORDERS_A_STEP = re.compile(
    r"\b(?:record|(?<!pull )request) (?!no\b)[^.;:]*?(?:person\.request|\bopen[- ]steps?\b)", re.IGNORECASE
)
"""The order itself, also beside a word of the main session."""


@pytest.fixture(scope="module")
def rules() -> harness.Rules:
    return harness.load_rules(str(harness_text.RULES))


def reads(entry: harness.Entry, audience: harness.Audience, switches: frozenset[str]) -> str:
    """The entry as the session reads it, on one line."""
    return " ".join(harness.selected(entry.text, audience, switches).split())


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.:]) (?=[-A-Z`#])", text)


def test_the_sessions_are_those_of_every_role() -> None:
    """The checks below cover the main session, the subagent, both orchestrators and the process analysis."""
    roles = {role for audience in SESSIONS.values() for role in audience.roles}
    assert roles == {"main", "subagent", "orchestrator", "hosted", "analysis"}


@pytest.mark.parametrize("session", SESSIONS, ids=str)
def test_every_session_reads_the_ban_on_a_stacked_pull_request(rules: harness.Rules, session: tuple[int, str]) -> None:
    audience = SESSIONS[session]
    for switches in STATES:
        assert STACKED in reads(rules.topics["reviews"], audience, switches)
        for name in ACTS:
            assert "stacked on another open one" in reads(rules.operations[name], audience, switches), name
        merge = reads(rules.topics["merge"], audience, switches)
        assert not merge or "no pull request it is stacked on is still open" in merge
        mode = reads(rules.topics["mode-coordinator"], audience, switches)
        assert not mode or "A job for a stacked pull request may come too early: the topic `reviews`" in mode
        assert ("the topic `pull-requests`" in mode) is (bool(mode) and audience.allows("github.push"))
        hosted = reads(rules.topics["hosted-orchestrator"], audience, switches)
        assert not hosted or "stacked on another open one waits, whatever the order covers" in hosted


@pytest.mark.parametrize("session", SESSIONS, ids=str)
def test_only_the_instructions_of_the_task_ask_for_a_merge(rules: harness.Rules, session: tuple[int, str]) -> None:
    audience = SESSIONS[session]
    for switches in STATES:
        merge = reads(rules.topics["merge"], audience, switches)
        assert bool(merge) is not bool(audience.roles & {"hosted", "analysis"})
        if merge:
            assert f"{ASKED}." in merge
            assert (UNASKED in merge) is ("hub_self_merge" not in switches)
            assert WINS in merge
            assert "When an instruction says draft only or no merge and the hub would merge it by itself, hold" in merge
        for entry in (*rules.topics.values(), *rules.operations.values()):
            for sentence in sentences(reads(entry, audience, switches)):
                if "not_eligible" in sentence:
                    assert UNASKED in sentence, entry.name
                    assert "hub_self_merge" not in switches, entry.name
                if "out of draft yourself" in sentence:
                    assert "unless an instruction says draft only" in sentence, entry.name
        own = reads(rules.topics["orchestrator-session"], audience, switches)
        assert bool(own) is ("orchestrator" in audience.roles)
        assert not own or (ASKED in own and "An instruction that says draft only keeps the draft." in own)


def orders(text: str) -> list[str]:
    """The sentences of a text for a subagent that could make it record an open step itself."""
    named = [sentence for sentence in sentences(text) if NAMES_A_STEP.search(sentence)]
    return [sentence for sentence in named if not OTHERS_STEP.search(sentence) or ORDERS_A_STEP.search(sentence)]


@pytest.mark.parametrize("session", SESSIONS, ids=str)
def test_a_text_leaves_the_open_step_to_the_main_session(rules: harness.Rules, session: tuple[int, str]) -> None:
    """The hub refuses `person.request` to a subagent (`agent_hub.operations.register`, check H4), so every sentence it
    reads in the core, a topic or an entry that names an open step says that the main session records it or that the
    subagent records none, and the text names the main agent as the one it reports to."""
    assert STEP in types.MAIN_ONLY
    audience = SESSIONS[session]
    if "subagent" not in audience.roles:
        return
    told = set()
    for switches in STATES:
        core = " ".join(harness.selected(rules.text, audience, switches).split())
        assert "record no open step" in core
        assert orders(core) == []
        for entry in (*rules.topics.values(), *rules.operations.values()):
            text = reads(entry, audience, switches)
            if entry.name == STEP:
                assert not text or "(main session only)" in text
                continue
            assert orders(text) == [], entry.name
            if "the main session records" in text.lower():
                told.add(entry.name)
                assert "main agent" in text, entry.name
    assert {"merge", "github.merge_base"} <= told
    assert ("pull-requests" in told) is audience.allows("github.push")


@pytest.mark.parametrize(
    "text",
    [
        "Record an open step.",
        "Then record it as an open step with the reason `sign_in`.",
        "Ask with `person.request`.",
        "Request `person.request` once your work is done.",
        "What is left is for a person (topic `open-steps`).",
        "Where the main session records nothing, record an open step yourself.",
    ],
)
def test_a_sentence_that_gives_a_subagent_an_open_step_is_found(text: str) -> None:
    assert orders(f"The work goes on. {text} The next sentence.") == [text]
