"""ADR-2294 (the switch `finding_classes`, Review 2 of #2294 at 66749ee9, D4): the device's approval gate
(`approval_gate.judge` and a round's `judge_repo`) and its review rule (`review_rule.facts`) read Review 2 with the
hub's switch, in both states, through the guard's real parser against the simulated GitHub of `test_approval_gate_a38`
(`World`): a count-bearing block (`merge_blockers` in place of `blocks_merge`) counts only while the switch is on, a v2
block with `blocks_merge` only while it is off, and a v1 block in both states."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_cli.a38_review import BLOCKING_REVIEW_REASON, render_review_record
from agent_runner.github import approval_gate, review_once, review_rule
from tests.platform.runner.github.test_approval_gate_a38 import (
    APPROVED,
    AUTHOR,
    FOOTER,
    HEAD,
    NUMBER,
    POLICY,
    PROMPT,
    REPO,
    REVIEW2_AT,
    World,
    judged,
    meeting_a38,
)


def second_v2(*, defects: int, signal: dict[str, Any], comment_id: int = 200) -> dict[str, Any]:
    """Review 2 of the head as the review tools post it in schema v2, with the merge signal `signal`: `blocks_merge`
    as before ADR-2294, or `merge_blockers` in its place (the switch on)."""
    lanes = [
        {
            "id": f"{name}-b",
            "result": "pass",
            "status": "complete",
            "provider": "Acme",
            "model": "Acme model",
            "model_number": "acme-1",
            "prompt": PROMPT,
        }
        for name in ("conformity", "logic")
    ]
    block = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": defects,
        "lanes": lanes,
        "set_aside": "none",
        **signal,
    }
    if defects:
        english, german = "There are defects that must be fixed.", "Es gibt Mängel, die behoben werden müssen."
    else:
        english, german = "No defects.", "Keine Mängel."
    body = (
        f"EN:\nSecond review with Acme model\n{english}\n\nDE:\nZweiter Review mit Acme model\n{german}\n\n"
        + render_review_record(block)
        + "<!-- A38-REVIEW:v1 -->\n```json\n"
        + json.dumps(block)
        + "\n```\n<!-- /A38-REVIEW:v1 -->\n"
    )
    return {"id": comment_id, "created_at": REVIEW2_AT, "updated_at": REVIEW2_AT, "user": AUTHOR, "body": body}


COUNTED_CLEAR = second_v2(defects=0, signal={"merge_blockers": 0})
COUNTED_BLOCKING = second_v2(defects=2, signal={"merge_blockers": 2})
FLAGGED_CLEAR = second_v2(defects=0, signal={"blocks_merge": False})
BLOCKING = [f"- A38: {BLOCKING_REVIEW_REASON}", f"- review: {BLOCKING_REVIEW_REASON}"]


def with_review_2(comment: dict[str, Any] | None) -> World:
    """A pull request that meets every A38 rule, its Review 2 replaced by `comment` (None: the v1 one it holds)."""
    world = meeting_a38()
    if comment is not None:
        world.comments[2] = comment
    return world


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The switch of the newest device state (`review_once.take`), restored after the test."""
    monkeypatch.setattr(review_once, "_SWITCH_HELD", [False])

    def hold(on: bool) -> None:
        review_once.take({"limits": {"finding_classes": on}})
        assert review_once.held() is on

    return hold


@pytest.mark.parametrize("classes", [False, True], ids=["off", "on"])
def test_a_v1_review_2_without_defects_approves_in_both_states(classes: bool) -> None:
    assert judged(with_review_2(None), classes=classes) == ("success", f"{APPROVED}\n{FOOTER}")


def test_with_the_switch_on_a_review_2_with_no_merge_blocker_approves() -> None:
    world = with_review_2(COUNTED_CLEAR)
    assert judged(world, classes=True) == ("success", f"{APPROVED}\n{FOOTER}")
    assert world.unanswered == []


def test_with_the_switch_on_a_review_2_with_merge_blockers_blocks() -> None:
    conclusion, summary = judged(with_review_2(COUNTED_BLOCKING), classes=True)
    assert conclusion == "failure"
    assert summary.splitlines()[:-1] == BLOCKING


@pytest.mark.parametrize("comment", [COUNTED_CLEAR, COUNTED_BLOCKING], ids=["clear", "blocking"])
def test_with_the_switch_off_a_count_of_merge_blockers_is_no_review_2(comment: dict[str, Any]) -> None:
    """Off, the parser refuses `merge_blockers` as an unknown key, exactly as before ADR-2294: no Review 2 counts."""
    conclusion, summary = judged(with_review_2(comment))
    assert conclusion == "failure"
    assert APPROVED not in summary


def test_a_review_2_with_blocks_merge_counts_only_while_the_switch_is_off() -> None:
    world = with_review_2(FLAGGED_CLEAR)
    assert judged(world) == ("success", f"{APPROVED}\n{FOOTER}")
    assert judged(world, classes=True)[0] == "failure"  # on, `blocks_merge` is replaced by `merge_blockers`


@pytest.mark.parametrize(
    ("on", "comment", "expected"),
    [
        (False, COUNTED_CLEAR, "failure"),
        (True, COUNTED_CLEAR, "success"),
        (False, FLAGGED_CLEAR, "success"),
        (True, FLAGGED_CLEAR, "failure"),
    ],
)
def test_a_round_judges_with_the_switch_of_the_newest_device_state(
    held: Any, on: bool, comment: dict[str, Any], expected: str
) -> None:
    """`judge_repo`, as the gate's round runs it, names the switch the runner keeps from its newest device state."""
    held(on)
    world = with_review_2(comment)
    context = SimpleNamespace(log=io.StringIO())
    approval_gate.gate_for(context).clock = lambda: 100.0
    count = asyncio.run(
        approval_gate.judge_repo(context, world, POLICY, REPO, numbers={NUMBER}, commits=set(), sweep=False)  # type: ignore[arg-type]
    )
    assert count == 1, context.log.getvalue()
    assert world.verdict()[0] == expected


@pytest.mark.parametrize(
    ("on", "comment", "expected"),
    [
        (False, None, "clean"),
        (True, None, "clean"),
        (False, COUNTED_CLEAR, "missing"),
        (True, COUNTED_CLEAR, "clean"),
        (False, COUNTED_BLOCKING, "missing"),
        (True, COUNTED_BLOCKING, "defects"),
        (False, FLAGGED_CLEAR, "clean"),
        (True, FLAGGED_CLEAR, "missing"),
    ],
)
def test_the_review_rule_reads_review_2_with_the_switch_of_the_newest_device_state(
    held: Any, on: bool, comment: dict[str, Any] | None, expected: str
) -> None:
    """`review_rule.facts`, the device's review rule of a merge, reads Review 2 with the held switch through the guard's
    own selection: a block the guard does not read in that state is no Review 2 (`missing`)."""
    held(on)
    world = with_review_2(comment)

    async def read() -> review_rule.Reviews:
        return await review_rule.facts(world, REPO, NUMBER, HEAD, review_rule.Requirement())  # type: ignore[arg-type]

    found = asyncio.run(read())
    assert (found.review1, found.review2) == ("ok", expected)
