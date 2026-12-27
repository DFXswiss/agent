"""U-HUB-outbox-push-parts (ADR-1191): the hub counts how many parts a push stores and how often one ends at the limit
with items left (`agent_hub.outbox.parts`), and its textfile shows both."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.outbox import parts, process, routes
from agent_hub.storage import textfile
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox

ALERT = {"alert": "vm_budget_exceeded", "value": 2}


@pytest.fixture(autouse=True)
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    """The figures from zero on, as after a start of the hub."""
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


def alternating(outbox: Outbox, count: int) -> list[Json]:
    """`count` items that take a part each: an event and an item that waits for the audit lock, in turn."""
    session = outbox.session()[1]
    return [
        outbox.output(seq, session) if seq % 2 else outbox.audit(seq, "runner.alert", ALERT, target_kind="device")
        for seq in range(1, count + 1)
    ]


def counted(pushes: parts.Pushes) -> tuple[dict[int, int], int]:
    """The numbers of parts that occurred with their pushes, and the pushes that ended at the limit."""
    counts, limited = pushes.snapshot()
    return {number: count for number, count in counts.items() if count}, limited


@pytest.mark.parametrize("count", range(1, process.PARTS + 1))
def test_a_push_counts_once_with_the_parts_it_stored(outbox: Outbox, pushes: parts.Pushes, count: int) -> None:
    """Up to a push of exactly the most parts, which leaves nothing and so did not end at the limit."""
    items = alternating(outbox, count)
    assert outbox.ok(*items)["acked_through"] == count
    assert counted(pushes) == ({count: 1}, 0)
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"replayed"}  # one part, whatever it holds
    assert counted(pushes) == (({1: 2} if count == 1 else {1: 1, count: 1}), 0)


def test_a_push_that_ends_at_the_limit_with_items_left_is_counted_as_such(outbox: Outbox, pushes: parts.Pushes) -> None:
    items = alternating(outbox, process.PARTS + 1)
    assert outbox.ok(*items)["acked_through"] == process.PARTS
    assert counted(pushes) == ({process.PARTS: 1}, 1)
    assert outbox.ok(*items[process.PARTS :])["acked_through"] == process.PARTS + 1
    assert counted(pushes) == ({1: 1, process.PARTS: 1}, 1)


@pytest.mark.parametrize("failing", range(1, process.PARTS + 1))
def test_a_push_that_a_part_ended_counts_the_parts_before_it(
    outbox: Outbox, pushes: parts.Pushes, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    """A push whose first part failed stored nothing and is not counted; no failure is the limit."""
    items = alternating(outbox, process.PARTS + 1)
    calls: list[int] = []

    def lost(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == failing:
            raise psycopg.OperationalError("lost")
        return process.process(*args, **kwargs)

    monkeypatch.setattr(routes, "process", lost)
    assert (outbox.push(*items).status_code == 200) == (failing > 1)
    assert outbox.position() == failing - 1
    assert counted(pushes) == (({failing - 1: 1} if failing > 1 else {}), 0)


def test_a_refused_push_is_not_counted(outbox: Outbox, pushes: parts.Pushes) -> None:
    assert outbox.push(outbox.output(2, outbox.session()[1])).status_code == 409
    assert counted(pushes) == ({}, 0)


def test_the_figures_are_a_histogram_and_a_counter_from_zero_on(pushes: parts.Pushes) -> None:
    assert [line.rsplit(" ", 1)[1] for line in pushes.lines() if not line.startswith("#")] == ["0"] * 8
    for number, left in ((1, False), (1, False), (3, True), (4, False), (4, True)):
        pushes.ended(number, left=left)
    assert pushes.lines() == [
        "# HELP agent_hub_outbox_push_parts Parts a push of the device outbox stored, one transaction each.",
        "# TYPE agent_hub_outbox_push_parts histogram",
        'agent_hub_outbox_push_parts_bucket{le="1.0"} 2',
        'agent_hub_outbox_push_parts_bucket{le="2.0"} 2',
        'agent_hub_outbox_push_parts_bucket{le="3.0"} 3',
        'agent_hub_outbox_push_parts_bucket{le="4.0"} 5',
        'agent_hub_outbox_push_parts_bucket{le="+Inf"} 5',
        "agent_hub_outbox_push_parts_sum 13",
        "agent_hub_outbox_push_parts_count 5",
        "# HELP agent_hub_outbox_pushes_limited_total Pushes of the device outbox that ended at the limit of parts with"
        " items left.",
        "# TYPE agent_hub_outbox_pushes_limited_total counter",
        "agent_hub_outbox_pushes_limited_total 1",
    ]


def test_the_textfile_job_writes_the_figures(
    pushes: parts.Pushes, writer: psycopg.Connection[Any], tmp_path: Path
) -> None:
    pushes.ended(process.PARTS, left=True)
    text = textfile.write(writer, tmp_path, 1.0).read_text(encoding="utf-8")
    assert "\n".join(pushes.lines()) in text
    assert "\nagent_hub_outbox_pushes_limited_total 1\n" in text
