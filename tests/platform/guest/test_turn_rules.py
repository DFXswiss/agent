"""#2194: every branch of `agent_guest.turn_rules` and of the piped worker's `sessions._final_text`, without a session.

The piped turns themselves run in `tests/platform/guest/sessions/test_piped_turn_rules.py`; here each rule is applied
directly to a session's meta as the control process keeps it, with the hub's own rules (`agent_hub.earlystop.rule`,
`agent_hub.movedtarget.rule`).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import early_stop, moved_target, sessions, turn_rules
from agent_guest.journal import Journal
from agent_hub.earlystop import rule as hub_rule
from agent_hub.movedtarget import rule as moved_rule

RULE = json.loads(json.dumps(hub_rule.RULE))
MOVED = json.loads(json.dumps(moved_rule.RULE))
SESSION = "01a26250-0000-7000-8000-0000000002b1"
WORK = "Fix the bug and open a pull request."
QUESTION = "The fix is pushed. Shall I also update the docs?"
EXCUSE = "The change is merged with develop. develop has moved again, merged, not tested. Shall I wait?"
BOTH = {early_stop.FIELD: RULE, moved_target.FIELD: MOVED}


@pytest.fixture
def context(journal: Journal) -> Any:
    """What the rules read of the control process's context: the journal database, which keeps the scope."""
    return SimpleNamespace(journal=journal)


def _working(context: Any, meta: dict[str, Any]) -> None:
    turn_rules.prompt_accepted(context, meta, SESSION, WORK, None)


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        ({"depth": 1}, True),
        ({"depth": 0}, False),
        ({"depth": "1"}, False),
        ({"depth": True}, False),
        ({}, False),
        ("not a mapping", False),
        (None, False),
    ],
)
def test_subagent_reads_only_an_int_depth_above_zero(identity: object, expected: bool) -> None:
    meta = {} if identity is None else {"identity": identity}
    assert turn_rules.subagent(meta) is expected


def test_a_failing_scope_is_written_to_the_error_output_and_changes_nothing(
    context: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(early_stop, "note_prompt", broken)
    turn_rules.prompt_accepted(context, BOTH, SESSION, WORK, None)
    assert "agent-guest-control: early-stop scope failed" in capsys.readouterr().err


def test_moved_reads_nothing_without_text_or_for_a_subagent() -> None:
    assert turn_rules.moved(BOTH, None) is None
    assert turn_rules.moved({**BOTH, "identity": {"depth": 1}}, EXCUSE) is None
    assert turn_rules.moved({early_stop.FIELD: RULE}, EXCUSE) is None
    assert turn_rules.moved(BOTH, EXCUSE) == moved_rule.VERSION


def test_a_failing_moved_target_check_is_none_and_written_to_the_error_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(moved_target, "matches", broken)
    assert turn_rules.moved(BOTH, EXCUSE) is None
    assert "agent-guest-control: moved-target check failed" in capsys.readouterr().err


def test_early_reads_nothing_without_text_or_for_a_subagent(context: Any) -> None:
    _working(context, BOTH)
    assert turn_rules.early(context, BOTH, SESSION, None) is None
    assert turn_rules.early(context, {**BOTH, "identity": {"depth": 2}}, SESSION, QUESTION) is None
    assert turn_rules.early(context, BOTH, SESSION, QUESTION) == {"rule": hub_rule.VERSION, "cause": "question"}


def test_a_failing_early_stop_check_is_none_and_written_to_the_error_output(
    context: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("broken")

    _working(context, BOTH)
    monkeypatch.setattr(early_stop, "matched", broken)
    assert turn_rules.early(context, BOTH, SESSION, QUESTION) is None
    assert "agent-guest-control: early-stop check failed" in capsys.readouterr().err


def test_a_turn_end_the_moved_target_rule_matched_is_never_also_an_early_stop(context: Any) -> None:
    _working(context, BOTH)
    assert turn_rules.turn_ended(context, BOTH, SESSION, EXCUSE) == (moved_rule.VERSION, None)
    assert turn_rules.turn_ended(context, BOTH, SESSION, QUESTION) == (
        None,
        {"rule": hub_rule.VERSION, "cause": "question"},
    )


def test_the_piped_path_reads_nothing_for_a_session_started_without_the_early_stop_rule(context: Any) -> None:
    """The switch `work_through` off, an older hub or runner: the start carries no early-stop rule, so the piped path
    reads no final text - also not against the moved-target rule, which has no switch of its own."""
    moved_only = {moved_target.FIELD: MOVED}
    _working(context, moved_only)
    assert turn_rules.piped_turn_ended(context, moved_only, SESSION, EXCUSE) == (None, None)
    assert turn_rules.piped_turn_ended(context, {}, SESSION, QUESTION) == (None, None)


def test_the_piped_path_reads_both_rules_for_a_session_started_with_the_early_stop_rule(context: Any) -> None:
    _working(context, BOTH)
    assert turn_rules.piped_turn_ended(context, BOTH, SESSION, EXCUSE) == (moved_rule.VERSION, None)
    assert turn_rules.piped_turn_ended(context, BOTH, SESSION, QUESTION) == (
        None,
        {"rule": hub_rule.VERSION, "cause": "question"},
    )


DONE = "All tests pass and both reviews are posted."


def test_only_an_applied_rule_without_a_finding_proves_a_checked_turn(context: Any) -> None:
    """#4681: no proof for a subagent, without a rule or a text, and when either rule matched; while no instruction of
    a person is known the proof names no scope."""
    nothing = (None, None)
    assert turn_rules.checked(context, BOTH, SESSION, DONE, nothing) == (hub_rule.VERSION, None)
    assert turn_rules.checked(context, BOTH, SESSION, QUESTION, nothing) is None
    _working(context, BOTH)
    assert turn_rules.checked(context, BOTH, SESSION, DONE, nothing) == (hub_rule.VERSION, early_stop.WORK)
    assert turn_rules.checked(context, BOTH, SESSION, None, nothing) is None
    assert turn_rules.checked(context, BOTH, SESSION, QUESTION, nothing) is None  # an early stop is no proof
    assert turn_rules.checked(context, {}, SESSION, DONE, nothing) is None
    assert turn_rules.checked(context, {**BOTH, "identity": {"depth": 1}}, SESSION, DONE, nothing) is None
    assert turn_rules.checked(context, BOTH, SESSION, DONE, (moved_rule.VERSION, None)) is None
    # a person's mere question: the turn is checked, and the scope says that it ended no work
    turn_rules.prompt_accepted(context, BOTH, SESSION, "What is the state?", None)
    assert turn_rules.checked(context, BOTH, SESSION, QUESTION, nothing) == (hub_rule.VERSION, early_stop.ONLY)


def test_a_failing_proof_is_none_and_written_to_the_error_output(
    context: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("broken")

    _working(context, BOTH)
    monkeypatch.setattr(early_stop, "applied", broken)
    assert turn_rules.checked(context, BOTH, SESSION, DONE, (None, None)) is None
    assert "agent-guest-control: early-stop proof failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (None, None),
        (SimpleNamespace(kind="session.state", body={"text": "done"}), None),
        (SimpleNamespace(kind="session.output", body={"text": 42}), None),
        (SimpleNamespace(kind="session.output", body={}), None),
        (SimpleNamespace(kind="session.output", body={"text": "All done."}), "All done."),
    ],
)
def test_the_final_text_of_a_piped_turn_is_only_the_text_of_its_output_record(record: object, expected: object) -> None:
    assert sessions._final_text(SimpleNamespace(record=record)) == expected
