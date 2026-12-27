"""ADR-497: the rule that a moved target branch is never a reason to wait stands, in one wording, in every text that
tells a session how to finish its work - the session rules (`images/harness/RULES.md`, also pinned by
`tests/platform/images/test_harness_rules.py`), `CONTRIBUTING.md` and `docs/pull-request-lifecycle.md` - and the
platform's answer says the same; none of them tells a session to wait for a target branch to stop moving.

The owner's correction of 2026-12-19 (ADR-497, amendment of that day) deleted the restriction that a session merges its
base into its own pull request's branch only on a conflict, a migration number or an order of the owner: no active
instruction, no answer of the platform and no conflict notice of the watch may carry it, or an equivalent of it,
again."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_hub.movedtarget import texts
from agent_runner.github import watch
from tests.platform import harness_text

ROOT = Path(__file__).resolve().parents[2]
TEXTS = ("images/harness/RULES.md", "CONTRIBUTING.md", "docs/pull-request-lifecycle.md")
NEVER = "is never a reason to wait"
WAITS = ("stops moving", "until develop", "when develop", "once the base stands still")
DELETED = (
    "only when GitHub reports a conflict",
    "only when github reports a conflict",
    "when the platform names a migration number your branch must change, or when the owner orders it",
    "the platform names a migration your branch must change, or the owner orders it",
    "never only because the base moved",
    "merge it again without a conflict",
    "merge the target into your branch only",
    "Merge the target into your branch only",
    "nothing is to be done about the target branch",
)
"""The deleted restriction in each wording it had (session rules, `github.merge_base`, CONTRIBUTING, the lifecycle, the
platform's answer and the keeper's notice of a new head); "nothing is to be done about the target branch" said it in
the answer as well."""


def flat(path: str) -> str:
    """The text on one line; the session rules together with their reference, which a session reads on demand."""
    text = harness_text.whole() if path == TEXTS[0] else (ROOT / path).read_text(encoding="utf-8")
    return " ".join(text.split())


@pytest.mark.parametrize("path", TEXTS)
def test_the_rule_stands_in_every_text_in_one_wording(path: str) -> None:
    text = flat(path)
    assert "A moved target branch is never a reason to wait" in text or "A moved target branch never changes" in text
    assert NEVER in text


@pytest.mark.parametrize("path", TEXTS)
def test_no_text_tells_a_session_to_wait_for_the_target(path: str) -> None:
    text = flat(path)
    for words in WAITS:
        assert words not in text, (path, words)


@pytest.mark.parametrize("path", TEXTS)
def test_no_text_restricts_merging_the_base_into_the_own_branch(path: str) -> None:
    text = flat(path)
    for words in DELETED:
        assert words not in text, (path, words)


def test_contributing_names_the_final_state_of_the_own_change() -> None:
    text = flat("CONTRIBUTING.md")
    assert '"Final state", "final head" and "final head of the change" always mean the state of your own change' in text


def test_the_platforms_answer_says_the_same() -> None:
    answer = " ".join(texts.ANSWER.split())  # the hub's answer since ADR-1316 P9b
    assert "a moved target branch is never a reason to wait" in answer
    assert '"final state" always means the state of your own change' in answer
    assert "Continue now with the next open step of your task on the current head" in answer
    for words in DELETED:
        assert words not in answer, words


def test_no_conflict_notice_restricts_merging_the_base() -> None:
    found = watch.Candidate("01930005-0000-7000-8000-000000000001", "Octo-Org/Hello", 7)
    notice = " ".join(watch._notice(found, branch="feature", base_ref="develop", base_sha="b" * 40).split())
    assert "never wait for" in notice  # the separate no-wait principle stays
    for words in DELETED:
        assert words not in notice, words
