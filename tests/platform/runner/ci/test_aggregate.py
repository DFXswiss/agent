"""The aggregate status `agent/ci` of a head's checks (`agent_runner.ci.aggregate`, spec 16 section 18.1 step 6):
every combination of up to three checks in every state, held or not, and the fail-closed rule - never `success` while
one check is red, cancelled, timed out, in error, in a state the aggregate does not know or never ran."""

from __future__ import annotations

import itertools

import pytest

from agent_runner.ci.aggregate import CONTEXT, DESCRIPTION_MAX, HELD, HELD_RECORD, SUPERSEDED, aggregate, shorten

STATES = ("queued", "running", "passed", "failed", "timed_out", "cancelled", "error", "lost")
"""Every state of a check (`controller.Run.state`) and one the aggregate does not know (`lost`)."""
NEGATIVE = frozenset({"failed", "timed_out", "cancelled", "error", "lost"})
COMBINATIONS = [
    tuple((f"c{index}", state) for index, state in enumerate(states))
    for size in (1, 2, 3)
    for states in itertools.product(STATES, repeat=size)
]


@pytest.mark.parametrize("held", [False, True])
def test_every_combination_follows_the_rules(held: bool) -> None:
    for checks in COMBINATIONS:
        states = [state for _name, state in checks]
        state, description = aggregate(checks, held=held)
        assert len(description) <= DESCRIPTION_MAX
        if any(found in NEGATIVE for found in states):
            # decided negative at once, also while other checks still run
            assert state == ("failure" if {"failed", "timed_out"} & set(states) else "error"), checks
            for name, found in checks:
                assert (f"{name} (" in description) == (found in NEGATIVE), checks
        elif all(found == "passed" for found in states):
            assert (state, description) == ("success", f"{len(states)} of {len(states)} passed")
        else:
            assert state == "pending", checks
        # fail-closed: green only when every check passed
        assert (state == "success") == all(found == "passed" for found in states), checks


def test_no_check_is_never_green() -> None:
    assert aggregate([], held=False) == ("error", "no check ran")
    assert aggregate([], held=True) == ("error", "no check ran")


@pytest.mark.parametrize(
    ("checks", "held", "expected"),
    [
        ([("format", "queued"), ("test", "queued")], True, ("pending", HELD)),
        ([("format", "queued"), ("test", "queued")], False, ("pending", "0 of 2 running, 2 queued")),
        ([("format", "running"), ("test", "queued")], False, ("pending", "1 of 2 running, 1 queued")),
        ([("format", "passed"), ("test", "running")], False, ("pending", "1 of 2 running, 1 passed")),
        (
            [("a", "passed"), ("b", "running"), ("c", "queued")],
            False,
            ("pending", "1 of 3 running, 1 queued, 1 passed"),
        ),
        ([("format", "passed"), ("test", "passed")], False, ("success", "2 of 2 passed")),
        ([("format", "failed"), ("test", "running")], False, ("failure", "1 of 2 not passed: format (failed)")),
        ([("format", "timed_out"), ("test", "passed")], False, ("failure", "1 of 2 not passed: format (timed out)")),
        ([("format", "cancelled"), ("test", "passed")], False, ("error", "1 of 2 not passed: format (cancelled)")),
        ([("format", "error"), ("test", "queued")], True, ("error", "1 of 2 not passed: format (error)")),
        ([("format", "lost")], False, ("error", "1 of 1 not passed: format (unknown)")),
        (
            [("format", "cancelled"), ("checks", "failed"), ("test", "passed")],
            False,
            ("failure", "2 of 3 not passed: format (cancelled), checks (failed)"),
        ),
    ],
)
def test_descriptions_name_the_stage_and_the_checks_that_did_not_pass(
    checks: list[tuple[str, str]], held: bool, expected: tuple[str, str]
) -> None:
    assert aggregate(checks, held=held) == expected


def test_a_long_description_is_cut_to_what_github_keeps() -> None:
    checks = [(f"check-{index:02d}-{'x' * 30}", "failed") for index in range(20)]
    state, description = aggregate(checks, held=False)
    assert state == "failure"
    assert len(description) == DESCRIPTION_MAX
    assert description.endswith("…")
    assert shorten("short") == "short"
    assert shorten("y" * DESCRIPTION_MAX) == "y" * DESCRIPTION_MAX


def test_the_names() -> None:
    assert CONTEXT == "agent/ci"
    assert SUPERSEDED == "superseded by a newer head"
    assert HELD == "waiting for the defect-free Review 1 comment of this head"
    assert HELD_RECORD == "waiting for a clean Review 1 record of this head"


def test_a_held_head_names_the_record_where_the_records_decide() -> None:
    queued = [("format", "queued"), ("test", "queued")]
    assert aggregate(queued, held=True, records=True) == ("pending", HELD_RECORD)
    assert aggregate(queued, held=True, records=False) == ("pending", HELD)
    assert aggregate(queued, held=False, records=True) == ("pending", "0 of 2 running, 2 queued")
