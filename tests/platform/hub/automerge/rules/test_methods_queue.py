"""A merge queue on the base allows no direct merge (ADR-1471, `agent_hub.automerge.rules.methods`).

GitHub refuses the merge call (`PUT /repos/{r}/pulls/{n}/merge`, `405`) on a base whose ruleset requires a merge queue,
so the hub orders no merge there: every other answer keeps the methods `test_rules_parity.py` compares with the device.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge.rules import methods

QUEUE = {"type": "merge_queue", "parameters": {"merge_method": "SQUASH", "grouping_strategy": "ALLGREEN"}}
SQUASH_ONLY = {"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}}
OPEN = {"allow_merge_commit": True, "allow_squash_merge": True, "allow_rebase_merge": True}


@pytest.mark.parametrize(
    "rules",
    [
        [QUEUE],
        [SQUASH_ONLY, QUEUE],
        [QUEUE, SQUASH_ONLY],
        [{"type": "deletion"}, QUEUE, {"type": "non_fast_forward"}],
        [{"type": "merge_queue"}],
        [{"type": "merge_queue", "parameters": None}],
    ],
)
def test_a_merge_queue_on_the_base_allows_no_direct_merge(rules: list[Any]) -> None:
    assert methods.allowed(OPEN, rules) == []


def test_without_a_merge_queue_the_methods_stay() -> None:
    assert methods.allowed(OPEN, [SQUASH_ONLY]) == ["squash"]
    assert methods.allowed(OPEN, [{"type": "deletion"}]) == ["merge", "squash", "rebase"]
    assert methods.allowed(OPEN, [{"type": "merge_queues"}]) == ["merge", "squash", "rebase"]


def test_a_rule_out_of_form_before_or_after_the_queue_is_out_of_form() -> None:
    with pytest.raises(ValueError, match="rule out of form"):
        methods.allowed(OPEN, [QUEUE, "not a rule"])
    with pytest.raises(ValueError, match="parameters out of form"):
        methods.allowed(OPEN, [QUEUE, {"type": "pull_request", "parameters": "x"}])
