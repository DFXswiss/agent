"""The hub's CI controller says and reads what the controller of a device did: the merge gate, the pages and the branch
rules know those words. The runner's functions are the comparison while the runner still has them."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.cicontrol import definition, texts
from agent_runner.ci import aggregate, controller
from agent_runner.ci import definition as runner_definition
from agent_runner.ci.github import BETWEEN, REPLACED, RUN_TITLES, RUNNING, run_phase
from tests.platform.hub.cicontrol.support import CHECKS, document

STATES = ("queued", "running", "passed", "failed", "timed_out", "cancelled", "error")


def test_the_aggregate_says_the_same_for_every_combination_of_three_checks() -> None:
    for states in itertools.chain([()], *(itertools.product(STATES, repeat=count) for count in (1, 2, 3))):
        checks = [(f"check-{index}", state) for index, state in enumerate(states)]
        for held, records in itertools.product((False, True), repeat=2):
            assert texts.aggregate(checks, held=held, records=records) == aggregate.aggregate(
                checks, held=held, records=records
            )
    many = [(f"a-check-with-a-long-name-{index}", "failed") for index in range(20)]
    assert texts.aggregate(many, held=False, records=True) == aggregate.aggregate(many, held=False, records=True)


@pytest.mark.parametrize("counts", [None, {}, {"passed": 3, "failed": 1, "skipped": None, "errors": True}])
@pytest.mark.parametrize("state", STATES[2:])
@pytest.mark.parametrize("reason", [None, "superseded"])
def test_the_end_of_a_check_reads_the_same(state: str, reason: str | None, counts: Any) -> None:
    assert texts.ended(state, reason, 61_999, counts) == controller.describe(state, reason, 61_999, counts)


def test_a_check_run_has_the_phases_and_words_of_the_one_a_device_writes() -> None:
    """ADR-4550: whoever leads, GitHub shows the same symbol for the same words."""
    said = [
        ("pending", "queued"),
        ("pending", texts.HELD),
        ("pending", "retry 1/3 after vm_lost"),
        ("pending", "running"),
        ("pending", "0 of 2 running, 2 queued"),
        ("pending", "1 of 2 running, 1 passed"),
        ("pending", "10 of 12 running"),
        ("success", "2 of 2 passed"),
        ("failure", "failed in 1m01s"),
        ("error", texts.SUPERSEDED),
    ]
    for state, text in said:
        for described in (text, texts.stamped("0123456789ab", text)):
            assert texts.phase("agent/checks", state, described, None) == run_phase(state, described)
    assert (texts.TITLES, texts.REPLACED) == (RUN_TITLES, REPLACED)
    assert (texts.RUNNING.pattern, texts.BETWEEN.pattern) == (RUNNING.pattern, BETWEEN.pattern)


def test_only_the_aggregate_of_a_head_that_began_stays_running_between_two_checks() -> None:
    between = "0 of 2 running, 1 queued, 1 passed"
    assert texts.phase("agent/ci", "pending", between, "in_progress") == ("in_progress", None)
    for context, before in (("agent/ci", None), ("agent/ci", "queued"), ("agent/ci", "completed")):
        assert texts.phase(context, "pending", between, before) == ("queued", None)
    assert texts.phase("agent/checks", "pending", "queued", "in_progress") == ("queued", None)
    assert texts.phase("agent/ci", "success", "2 of 2 passed", "in_progress") == ("completed", "success")


def test_a_check_another_writer_of_the_hub_reports_makes_the_definition_invalid() -> None:
    """Else the hub would ask for a check run its App may not write and the head waited for ever."""
    for name in ("hub", "migrations", "light-checks"):
        found = definition.parse(document([{"name": name, "kind": "light", "command": "make", "cpus": 1}]))
        assert (found.checks, found.invalid) == ((), ".agent/ci.json invalid at /name")


def test_the_stamp_stands_in_front_and_the_text_keeps_githubs_bound() -> None:
    assert texts.stamped("0123456789ab", "2 of 2 passed") == "[0123456789ab] 2 of 2 passed"
    assert len(texts.stamped("0123456789ab", "x" * 500)) == texts.DESCRIPTION_MAX


def test_a_waiting_check_says_no_room_only_after_a_judgement_of_the_devices() -> None:
    asked = datetime(2026, 12, 31, 11, 59, tzinfo=UTC)
    judged = {"why": "room", "devices": {"a": "cpu", "b": "disk"}, "since": "2026-12-31T12:03:00+00:00"}
    said = {
        None: "in the queue for the next round of placements",
        # the same words: a check that changes between the two with every round writes nothing to GitHub
        "queue": "not judged now: earlier checks or other work of the hub went first",
        "busy": "not judged now: earlier checks or other work of the hub went first",
    }
    for why, text in said.items():
        waits = None if why is None else {"why": why, "since": asked.isoformat()}
        assert texts.waiting(4, asked, waits) == f"{text}; waits since 11:59 UTC"
    # public: nothing about the devices, not even how many there are
    room = "no device had room for a 4-core CI VM at 12:03 UTC; waits since 11:59 UTC"
    assert texts.waiting(4, asked, judged) == room


@pytest.mark.parametrize(
    "checks",
    [
        CHECKS,
        [{"name": "one", "command": "make", "cpus": 2}],  # without a kind: heavy
        [{"name": "one", "kind": "light", "command": "make", "size": "standard", "cwd": "web"}],
    ],
)
def test_the_light_checks_are_read_as_the_runner_read_them(checks: list[dict[str, Any]]) -> None:
    raw = document(checks)
    found = definition.parse(raw)
    assert found.invalid is None
    assert [(c.name, c.command, c.cwd, c.cpus, c.timeout_seconds) for c in found.checks] == [
        (c.name, c.command, c.cwd, c.cpus, c.timeout_seconds)
        for c in runner_definition.parse(raw)
        if c.kind == runner_definition.LIGHT
    ]


@pytest.mark.parametrize("raw", [b"{", json.dumps({"version": 1, "checks": [{"name": "one"}]}).encode()])
def test_a_document_that_does_not_fit_has_no_check_and_says_where(raw: bytes) -> None:
    found = definition.parse(raw)
    assert found.checks == ()
    assert str(found.invalid).startswith(".agent/ci.json invalid at /")
