"""ADR-497: the rule that a moved target branch is never a reason to wait stands, in one wording, in every text that
tells a session how to finish its work - the session rules (`images/harness/RULES.md`, also pinned by
`tests/platform/images/test_harness_rules.py`), `CONTRIBUTING.md` and `docs/pull-request-lifecycle.md` - and the
platform's answer says the same; none of them tells a session to wait for a target branch to stop moving."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.github import moved_target

ROOT = Path(__file__).resolve().parents[2]
TEXTS = ("images/harness/RULES.md", "CONTRIBUTING.md", "docs/pull-request-lifecycle.md")
MERGE_ONLY = (
    "only when GitHub reports a conflict for your pull request, when the platform names a migration number your branch"
    " must change, or when the owner orders it"
)
NEVER = "is never a reason to wait"
WAITS = ("stops moving", "until develop", "when develop", "once the base stands still")


def flat(path: str) -> str:
    return " ".join((ROOT / path).read_text(encoding="utf-8").split())


@pytest.mark.parametrize("path", TEXTS)
def test_the_rule_stands_in_every_text_in_one_wording(path: str) -> None:
    text = flat(path)
    assert "A moved target branch is never a reason to wait" in text or "A moved target branch never changes" in text
    assert NEVER in text
    assert MERGE_ONLY in text


@pytest.mark.parametrize("path", TEXTS)
def test_no_text_tells_a_session_to_wait_for_the_target(path: str) -> None:
    text = flat(path)
    for words in WAITS:
        assert words not in text, (path, words)


def test_contributing_names_the_final_state_of_the_own_change() -> None:
    text = flat("CONTRIBUTING.md")
    assert '"Final state", "final head" and "final head of the change" always mean the state of your own change' in text


def test_the_platforms_answer_says_the_same() -> None:
    answer = " ".join(moved_target.ANSWER.split())
    assert MERGE_ONLY in answer
    assert "a moved target branch is never a reason to wait" in answer
