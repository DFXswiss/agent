"""The runner's form check of a finding of `review.verdict` `record` (`agent_runner.operations.checks._finding`,
`contracts/ops/objects.json#/$defs/review_record`): a `reopens` that is not the text of an ID fails the check like
every other field and never raises. No hub accepted such a record before, so this is no new rule and no runner raise.
The file is listed in `tests/platform/light-consistency.json`.
"""

from __future__ import annotations

import pytest

from agent_runner.operations import checks

ID = "0193002d-0000-7000-8000-000000000007"


@pytest.mark.parametrize(
    "reopens",
    [None, 7, 1.5, True, [], {}, ["0193002d-0000-7000-8000-000000000007"], "", "not-an-id", "0193002d-0000-7000-8000"],
)
def test_a_reopens_that_is_no_id_fails_the_form_and_never_raises(reopens: object) -> None:
    assert checks._finding({"class": "task_todo", "reopens": reopens}) is False


def test_a_reopens_that_is_an_id_passes_the_form() -> None:
    assert checks._finding({"class": "task_todo", "reopens": ID}) is True
    assert checks._finding({"class": "task_todo"}) is True
    assert checks._finding({"class": "merge_blocker", "harm": "data"}) is True
