"""U-HUB-capacity-rebalance-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87; ML-14 of ADR-2020): every single
statement of the job `capacity.rebalance` answers within the maximum while another transaction holds the global audit
lock (`AUDIT_LOCK`) `HOLD_SECONDS` at a time, again and again - in production on 2026-12-22 the job waited 150 ms to 2.1
s for that lock (`pg_advisory_xact_lock` in `rebalance._locked`), behind the audited writes of the hub, which hold it
until their commits - and the job still does its work.

Each kind of work of the job gets a scene of its own (the scenes of `test_rebalance_audit_lock`) and whole rounds of
the job (`rebalance.run`), each sent into a hold and owned by the job as the job runner owns it (`timing.attributed`,
the hub's own statement figures, `agent_hub.http.timing`), until the kind's work is done, at most `ROUNDS`:

1. short: a task on a short device and a device with room (the releases of ADR-631, `rebalance._locked`);
2. overdue: a release mark nobody answered (`marks.expire`);
3. stuck: a work start stuck in the short device's queue (the queue rule of ADR-953, through `rebalance.consider`);
4. stale: the same with a flag `move_after_turn` of an earlier turn (`stuck.clear_stale`);
5. no_room: a stuck start without room anywhere (`stuck.record`, its once-per-cooldown read under the lock);
6. balance: idle sessions on one device and none on the other (ADR-1452, through `rebalance._locked`).

The job waits for none of the holds - no statement over the maximum - and its steps, tried again while the lock is held
(`agent_hub.capacity.steps`), do every kind's work within `ROUNDS` rounds while the holder keeps going; no round takes
longer than the round's retry time (`steps.ROUND_RETRY_SECONDS`) and `ROUND_SLACK_SECONDS`. Before the fix the job's
lock statement waits for each hold (figures in `docs/platform/hub-call-inventory.md`, F3). Synthetic data.

Each kind runs with the switch `central_images` off and on (the fixture `central_images`, ML-05): on, the live image
builds count in the occupancy, and the moves of the kinds `MOVES` read their RAM again under the lock
(`room.with_image_memory`, one statement more), each statement still within the maximum; off, nothing of it runs.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import marks, rebalance, steps
from agent_hub.http import maximum, timing
from tests.platform.hub.capacity.test_balance_moves import calm, marked, tasks
from tests.platform.hub.capacity.test_moves import ROOM, SHORT
from tests.platform.hub.capacity.test_rebalance_audit_lock import scene
from tests.platform.hub.capacity.test_stuck import STUCK, Rule, waits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.test_head_read_installation_lock_timing import HOLD_SECONDS, Holder, _while_held
from tests.platform.hub.images.occupancy_switch import Switched

__all__ = ["scene"]

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""
ROUNDS = 3
"""Whole rounds of the job per kind within which its work is done while the holder keeps going."""
ROUND_SLACK_SECONDS = 1.0
"""What a round may take beyond its retry time: its own statements on a slow runner."""
JOB = "capacity.rebalance"
OWNER = f"job {JOB}"

Done = Callable[[], bool]


def _short(scene: Rule) -> Done:
    _task, session = scene.task()
    scene.make_short()
    return lambda: scene.mark(session).open


def _overdue(scene: Rule) -> Done:
    _task, session = scene.task()
    scene.make_short()
    assert rebalance.run(scene.context) == 1
    scene.desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    scene.desk.online(scene.short, ROOM)  # not short any more: the round clears the mark and asks no new one
    scene.desk.online(scene.room, ROOM)
    return lambda: scene.mark(session).closed_at is not None


def _stuck(scene: Rule) -> Done:
    task, _session = scene.task()
    scene.queue(scene.short, task, waited=STUCK)
    return lambda: [detail["outcome"] for detail in waits(scene, task)] == ["moving"]


def _stale(scene: Rule) -> Done:
    task, _session = scene.task()
    scene.desk.execute("UPDATE hub.task SET move_after_turn = %s WHERE id = %s", scene.now() - timedelta(days=1), task)
    scene.queue(scene.short, task, waited=STUCK)
    return lambda: [detail["outcome"] for detail in waits(scene, task)] == ["moving"]


def _no_room(scene: Rule) -> Done:
    task, _session = scene.task()
    scene.desk.online(scene.room, SHORT)
    scene.queue(scene.short, task, waited=STUCK)
    return lambda: [detail["outcome"] for detail in waits(scene, task)] == ["no_room"]


def _balance(scene: Rule) -> Done:
    found = tasks(scene, 3)
    calm(scene)
    return lambda: len(marked(scene, found)) == 1


KINDS: dict[str, Callable[[Rule], Done]] = {
    "short": _short,
    "overdue": _overdue,
    "stuck": _stuck,
    "stale": _stale,
    "no_room": _no_room,
    "balance": _balance,
}
"""The kinds of work of the job (module docstring): the scene's work and whether a round has done it."""
MOVES = frozenset({"short", "stuck", "balance"})
"""The kinds whose work is a move picked under the lock (`room.pick`, `balance.consider`): each reads the RAM of the
live image builds again there (`room.with_image_memory`), one statement more with the switch `central_images` on."""


def _figures(found: timing.Timings, kind: str, rounds: list[float], lines: list[str]) -> tuple[int, float]:
    """The job's statements of one kind: the number over the bound and the slowest, in ms; the lines name the five
    slowest shapes."""
    statements = [item for item in found.snapshot().statements if item.owner == OWNER]
    assert statements, f"{kind}: no statement of the job was recorded"
    over = sum(item.over for item in statements)
    slowest = max(item.largest for item in statements) * 1000
    lines.append(
        f"{kind}: {len(rounds)} rounds, slowest round {max(rounds) * 1000:.1f} ms, slowest statement {slowest:.1f} ms,"
        f" {over} statements over the maximum"
    )
    for item in sorted(statements, key=lambda statement: -statement.largest)[:5]:
        lines.append(
            f"{kind}: {item.shape.text[:70]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms, {item.over} over"
        )
    return over, slowest


@pytest.mark.timing
@pytest.mark.timeout(600)
@pytest.mark.parametrize("kind", list(KINDS))
def test_the_job_waits_for_no_audit_lock_and_does_its_work_beside_repeated_holds(
    scene: Rule, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, kind: str, central_images: Switched
) -> None:
    done = KINDS[kind](scene)
    assert not done()
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    central_images.seed(migrated_db)  # ML-05: switched on, the live image builds count and a move reads their RAM
    lines: list[str] = []
    rounds: list[float] = []
    finished = False
    before = sum(steps.SKIPPED.values())
    holder = Holder(migrated_db, AUDIT_LOCK)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as probe, holder:
        for _ in range(ROUNDS):
            _while_held(probe)
            begun = time.perf_counter()
            with timing.attributed(JOB):
                rebalance.run(scene.context)
            rounds.append(time.perf_counter() - begun)
            finished = done()
            if finished:
                break
    over, slowest = _figures(found, kind, rounds, lines)
    lines.append(
        f"{kind}: done {finished} after {len(rounds)} rounds; {sum(steps.SKIPPED.values()) - before} steps skipped;"
        f" {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms"
    )
    print("\n".join(lines))
    assert over == 0, lines
    assert slowest <= BOUND * 1000, lines
    assert finished, lines
    assert max(rounds) <= steps.ROUND_RETRY_SECONDS + ROUND_SLACK_SECONDS, lines
    if kind in MOVES:
        assert central_images.moves() > 0, lines  # the move read the image RAM again under the lock
    central_images.check()  # switch on: one `IMAGE_BUILDS` and one `IMAGE_MEMORY_SQL` per call; off: none
