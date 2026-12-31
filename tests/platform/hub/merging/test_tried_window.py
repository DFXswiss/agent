"""U-HUB-merging (ADR-1660 section 4, note 17): the window of the requests with an attempt that each pass looks at for
the proof of their merge (`executor._tried_window`, `executor._settle_tried`) moves on from pass to pass, wraps to the
first request at the end, and a pass ends at most `BASES_PER_PASS` proven requests of its window; a proven request the
window has not reached yet, or that a pass skipped, is settled by a later pass (Review 2 of #4464, finding 1)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.merging import executor
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, merged_in_facts
from tests.platform.hub.merging.test_executor_workflows import queued

NUMBERS = tuple(range(701, 708))
"""Seven requests with an attempt, r1 to r7, the oldest first."""
WINDOW = 3
PER_PASS = 2


def _tried(checkpoints: Checkpoints) -> dict[int, str]:
    """The seven requests, each tried once and back in the queue (`lease_expired`), one second apart in age."""
    engine, desk = Engine(), checkpoints.outbox.desk
    made = {number: queued(checkpoints, number, engine) for number in NUMBERS}
    start = checkpoints.outbox.hub.clock() - timedelta(hours=1)
    for offset, (_number, ident) in enumerate(made.items()):
        desk.execute(
            "UPDATE hub.merge_request SET attempts = 1, reason = 'lease_expired', created_at = %s WHERE id = %s",
            start + timedelta(seconds=offset),
            ident,
        )
    return made


def _pass(checkpoints: Checkpoints) -> int:
    hub = checkpoints.outbox.hub
    return executor._settle_tried(hub.pool, hub.clock)


def _merged(checkpoints: Checkpoints, made: dict[int, str]) -> list[int]:
    rows = checkpoints.outbox.desk.rows("SELECT id::text FROM hub.merge_request WHERE state = 'merged'")
    ended = {str(row[0]) for row in rows}
    return [number for number, ident in made.items() if ident in ended]


def test_the_window_moves_on_wraps_and_ends_at_most_a_pass_s_share(
    checkpoints: Checkpoints, monkeypatch: Any
) -> None:
    """With a window of 3 and 2 proven requests ended per pass: r5, proven beyond the first window, ends in the second
    pass; the third window wraps from r7 to r1 and r2, and ends r1; of r3, r4 and r6, all proven in the fourth window,
    that pass ends two and the fifth, after the window came round, the third."""
    monkeypatch.setattr(executor, "TRIED_WINDOW", WINDOW)
    monkeypatch.setattr(executor, "BASES_PER_PASS", PER_PASS)
    monkeypatch.setattr(executor, "_tried_from", [])  # a new process begins at the first request
    made = _tried(checkpoints)
    r = dict(zip(range(1, 8), NUMBERS, strict=True))
    merged_in_facts(checkpoints, r[5])
    assert (_pass(checkpoints), _merged(checkpoints, made)) == (0, [])  # window r1-r3: r5 not reached yet
    assert (_pass(checkpoints), _merged(checkpoints, made)) == (1, [r[5]])  # window r4-r6
    merged_in_facts(checkpoints, r[1])
    assert (_pass(checkpoints), _merged(checkpoints, made)) == (1, [r[1], r[5]])  # window r7, then r1-r2 from the first
    for n in (3, 4, 6):
        merged_in_facts(checkpoints, r[n])
    assert (_pass(checkpoints), _merged(checkpoints, made)) == (2, [r[1], r[3], r[4], r[5]])  # r3, r4, r6: two of three
    assert (_pass(checkpoints), _merged(checkpoints, made)) == (1, [r[1], r[3], r[4], r[5], r[6]])  # r7, r2, r6
    left = checkpoints.outbox.desk.rows(
        "SELECT number, state, attempts FROM hub.merge_request WHERE number = ANY(%s) AND state <> 'merged'"
        " ORDER BY number",
        [r[2], r[7]],
    )
    assert left == [(r[2], "queued", 1), (r[7], "queued", 1)]  # never proven: untouched


def test_the_production_window_and_share_are_the_documented_ones() -> None:
    """ADR-1660 note 17 names 200 requests with an attempt per window and 20 proven ones ended per pass."""
    assert (executor.TRIED_WINDOW, executor.BASES_PER_PASS) == (200, 20)
