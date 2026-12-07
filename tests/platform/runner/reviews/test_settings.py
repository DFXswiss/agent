"""U-RUN-reviews (KOR-51, ADR-094 section 5): the optional `merge_criteria` and `separate_duties` of a
`settings.workgroup` body, and its optional `fixed_tasks` (CI-04); any other shape refuses the event."""

from __future__ import annotations

import pytest

from agent_runner.operations.settings import MAX_REPOSITORIES, MergeCriteria, SettingsInvalid, parse

BASE = {"repositories": [], "protected_branches": [], "pr_draft_default": True}
TASK = "0193000c-0000-7000-8000-0000000000c3"
OTHER = "0193000c-0000-7000-8000-0000000000d3"


def test_defaults_require_nothing() -> None:
    found = parse(BASE)
    assert (found.merge_criteria, found.separate_duties) == (MergeCriteria(), False)
    assert (found.fixed_tasks, found.is_fixed_task(TASK)) == (frozenset(), False)


def test_fixed_tasks_name_the_task_of_each_repository() -> None:
    found = parse({**BASE, "fixed_tasks": {"example-org/app": TASK, "example-org/lib": TASK}})
    assert found.fixed_tasks == frozenset({("example-org/app", TASK), ("example-org/lib", TASK)})
    assert (found.is_fixed_task(TASK), found.is_fixed_task(OTHER)) == (True, False)
    assert parse({**BASE, "fixed_tasks": {}}).fixed_tasks == frozenset()


@pytest.mark.parametrize(
    "fixed",
    [
        [],
        "example-org/app",
        {"Example-Org/app": TASK},
        {"no-slash": TASK},
        {1: TASK},
        {"example-org/app": "ci-task"},
        {"example-org/app": 7},
        {"example-org/app": TASK.upper()},
        {f"example-org/r{index}": TASK for index in range(MAX_REPOSITORIES + 1)},
    ],
)
def test_fixed_tasks_of_another_shape_are_refused(fixed: object) -> None:
    with pytest.raises(SettingsInvalid, match="fixed_tasks"):
        parse({**BASE, "fixed_tasks": fixed})


def test_criteria_and_separation() -> None:
    found = parse(
        {
            **BASE,
            "merge_criteria": {
                "passed_verdicts": 2,
                "verdict_profile": "qa",
                "checks_green": True,
                "github_approvals": 1,
            },
            "separate_duties": True,
        }
    )
    assert found.merge_criteria == MergeCriteria(2, "qa", True, 1)
    assert found.separate_duties is True


@pytest.mark.parametrize(
    "extra",
    [
        {"merge_criteria": []},
        {"merge_criteria": {"other": 1}},
        {"merge_criteria": {"passed_verdicts": -1}},
        {"merge_criteria": {"passed_verdicts": True}},
        {"merge_criteria": {"verdict_profile": "Bad"}},
        {"merge_criteria": {"verdict_profile": 1}},
        {"merge_criteria": {"checks_green": "yes"}},
        {"separate_duties": 1},
        {"unknown": True},
    ],
)
def test_other_shapes_are_refused(extra: dict[str, object]) -> None:
    with pytest.raises(SettingsInvalid):
        parse({**BASE, **extra})
