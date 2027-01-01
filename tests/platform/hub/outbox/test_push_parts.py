"""U-HUB-outbox-push-parts (ADR-1191): the hub counts how many parts a push stores and how often one ends at the limit
with items left (`agent_hub.outbox.parts`), and its textfile shows both."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.audit import turns
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.outbox import parts, process, routes
from agent_hub.storage import textfile
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import LIMIT, STEP
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, item, sample

ALERT = {"alert": "vm_budget_exceeded", "value": 2}


@pytest.fixture(autouse=True)
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    """The figures from zero on, as after a start of the hub."""
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


@pytest.fixture(autouse=True)
def apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """An `audit` item stands apart from events here, as every item does that is none of `FREE_KINDS`."""
    monkeypatch.setattr(process, "FREE_KINDS", process.FREE_KINDS - {"audit"})


def alternating(outbox: Outbox, count: int) -> list[Json]:
    """`count` items that take a part each: an event and an item that never shares a part with one, in turn."""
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


def test_a_part_that_ends_at_a_reseal_before_its_first_new_item_is_not_counted(
    outbox: Outbox, pushes: parts.Pushes
) -> None:
    """The part commits without an item: as the first part it leaves a push that is not counted, also behind a resend;
    as a later part it adds nothing to the parts before it."""
    session = outbox.session()[1]
    assert outbox.ok(outbox.output(1, session, epoch=3))["results"] == [{"origin_seq": 1, "status": "reseal"}]
    assert counted(pushes) == ({}, 0)
    alert = outbox.audit(1, "runner.alert", ALERT, target_kind="device")
    behind = outbox.ok(alert, outbox.output(2, session, epoch=3))
    assert [result["status"] for result in behind["results"]] == ["ok", "reseal"]
    assert counted(pushes) == ({1: 1}, 0)
    again = outbox.ok(alert, outbox.output(2, session, epoch=3))
    assert [result["status"] for result in again["results"]] == ["replayed", "reseal"]
    assert outbox.position() == 1
    assert counted(pushes) == ({1: 1}, 0)


def test_a_push_that_ends_at_a_held_work_vm_before_its_first_new_item_is_not_counted(
    outbox: Outbox, pushes: parts.Pushes
) -> None:
    session = outbox.session()[1]
    vm = "wvm-0000ab01"
    first = outbox.usage(1, session)
    reported = sample("workvm", vm, outbox.now(), session_id=session, cpus=2, purpose="ci")
    held = item(2, "metrics", {"samples": [reported]})
    outbox.ok(first)
    assert counted(pushes) == ({1: 1}, 0)
    with outbox.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.workvm:' || %s, 0))", (vm,))
        assert outbox.ok(held) == {"acked_through": 1, "results": []}
        assert outbox.statuses(first, held) == [(1, "replayed", None)]  # more than resends, and nothing stored
    assert counted(pushes) == ({1: 1}, 0)
    assert outbox.statuses(held) == [(2, "ok", None)]
    assert counted(pushes) == ({1: 2}, 0)


def test_a_later_part_of_nothing_but_resends_is_not_counted(
    outbox: Outbox, pushes: parts.Pushes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another push of the device stored the later part's item meanwhile."""
    items = alternating(outbox, 2)
    calls: list[int] = []

    def overtaken(connection: Any, device: Any, raw: Any, **options: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            with outbox.hub.pool.connection() as other, other.transaction():
                process.process(other, device, raw, **{**options, "before": None})
        return process.process(connection, device, raw, **options)

    monkeypatch.setattr(routes, "process", overtaken)
    assert outbox.statuses(*items) == [(1, "ok", None), (2, "replayed", None)]
    assert (len(calls), outbox.position()) == (2, 2)
    assert counted(pushes) == ({1: 1}, 0)


def test_a_later_part_sent_back_into_the_turn_runs_again_alone(
    outbox: Outbox, pushes: parts.Pushes, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule 2d: a push without a turn finds a refused item in its second part while another transaction holds the audit
    lock. The first part stays committed while the push waits for its turn; in it only the second part runs again, and
    the results, the frames and the count hold each part once."""
    monkeypatch.setattr(process, "FREE_KINDS", process.FREE_KINDS - {"usage"})  # as of a platform device: a part apart
    session = outbox.session()[1]
    items = [outbox.output(1, session), outbox.usage(2, session), outbox.usage(3, new_id())]
    ran: list[tuple[int, bool, bool]] = []
    asked, free = threading.Event(), threading.Event()
    run = turns.PUSHES.run

    def noted(*args: Any, **options: Any) -> Any:
        before = options["before"]
        ran.append((0 if before is None else before.acked_through, options["audited"], options["turn"]))
        return process.process(*args, **options)

    async def held(work: Callable[[], Any]) -> Any:
        asked.set()
        while not free.is_set():
            await asyncio.sleep(STEP)
        return await run(work)

    monkeypatch.setattr(routes, "process", noted)
    monkeypatch.setattr(turns.PUSHES, "run", held)
    published.clear()
    with ThreadPoolExecutor(1) as caller:
        with outbox.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            answer = caller.submit(outbox.ok, *items)
            try:
                assert asked.wait(LIMIT), "the push never asked for a turn"
                assert [receipt[0] for receipt in outbox.receipts()] == [1]
                assert outbox.position() == 1
                # the second part twice: without savepoints to the refused item, then with them to the held lock
                assert ran == [(0, False, False), (1, False, False), (1, False, False)]
            finally:
                free.set()
        answered = answer.result()
    assert answered["acked_through"] == 3
    assert [(one["origin_seq"], one["status"]) for one in answered["results"]] == [
        (1, "ok"),
        (2, "ok"),
        (3, "rejected"),
    ]
    assert ran == [(0, False, False), (1, False, False), (1, False, False), (1, True, True)]
    assert [receipt[0] for receipt in outbox.receipts()] == [1, 2, 3]
    assert len(outbox.rejected_audit()) == 1
    assert [entry.frame for entry in published.items()].count("event") == 1
    assert counted(pushes) == ({2: 1}, 0)


def test_the_figures_are_a_histogram_and_a_counter_from_zero_on(pushes: parts.Pushes) -> None:
    assert parts.MOST == process.PARTS + process.QUIET_PARTS == 8  # one bucket per number of parts a push may store
    assert [line.rsplit(" ", 1)[1] for line in pushes.lines() if not line.startswith("#")] == ["0"] * (parts.MOST + 4)
    # a later part that failed is no limit, and neither is a push of the most parts that left nothing
    for number, limited in ((1, False), (1, False), (3, False), (4, False), (4, True), (6, False), (8, False)):
        pushes.ended(number, limited=limited)
    assert pushes.lines() == [
        "# HELP agent_hub_outbox_push_parts Parts a push of the device outbox stored, one transaction each.",
        "# TYPE agent_hub_outbox_push_parts histogram",
        'agent_hub_outbox_push_parts_bucket{le="1.0"} 2',
        'agent_hub_outbox_push_parts_bucket{le="2.0"} 2',
        'agent_hub_outbox_push_parts_bucket{le="3.0"} 3',
        'agent_hub_outbox_push_parts_bucket{le="4.0"} 5',
        'agent_hub_outbox_push_parts_bucket{le="5.0"} 5',
        'agent_hub_outbox_push_parts_bucket{le="6.0"} 6',
        'agent_hub_outbox_push_parts_bucket{le="7.0"} 6',
        'agent_hub_outbox_push_parts_bucket{le="8.0"} 7',
        'agent_hub_outbox_push_parts_bucket{le="+Inf"} 7',
        "agent_hub_outbox_push_parts_sum 27",
        "agent_hub_outbox_push_parts_count 7",
        "# HELP agent_hub_outbox_pushes_limited_total Pushes of the device outbox that ended at the limit of parts with"
        " items left.",
        "# TYPE agent_hub_outbox_pushes_limited_total counter",
        "agent_hub_outbox_pushes_limited_total 1",
    ]


def test_the_textfile_job_writes_the_figures(
    pushes: parts.Pushes, writer: psycopg.Connection[Any], tmp_path: Path
) -> None:
    pushes.ended(process.PARTS, limited=True)
    text = textfile.write(writer, tmp_path, 1.0).read_text(encoding="utf-8")
    assert "\n".join(pushes.lines()) in text
    assert "\nagent_hub_outbox_pushes_limited_total 1\n" in text
