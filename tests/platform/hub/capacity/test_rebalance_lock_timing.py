"""U-HUB-capacity-rebalance-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87; ML-14 of ADR-2020): every single
statement of the job `capacity.rebalance` answers within 100 ms while another transaction holds the global audit lock
(`AUDIT_LOCK`) `HOLD_SECONDS` at a time, again and again - in production on 2026-12-22 the job waited 150 ms to 2.1 s
for that lock (`pg_advisory_xact_lock` in `rebalance._locked`), behind the audited writes of the hub, which hold it
until their commits.

Each kind of work of the job gets a scene of its own (the scenes of `test_rebalance_audit_lock`) and `ROUNDS` whole
rounds of the job (`rebalance.run`), each sent into a hold and owned by the job as the job runner owns it
(`timing.attributed`, the hub's own statement figures, `agent_hub.http.timing`):

1. short: a task on a short device and a device with room (the releases of ADR-631, `rebalance._locked`);
2. overdue: a release mark nobody answered (`marks.expire`);
3. stuck: a work start stuck in the short device's queue (the queue rule of ADR-953, through `rebalance.consider`);
4. no_room: the same without room anywhere (`stuck.record`, its once-per-cooldown read under the lock);
5. balance: idle sessions on one device and none on the other (ADR-1452, through `rebalance._locked`).

The job waits for none of the holds: no statement over 100 ms, and at least one round per kind ran wholly within a
single hold and did nothing. Once the holder stopped, the next round does the kind's work. Before the fix the same test
fails on the job's lock statement (figures in `docs/platform/hub-call-inventory.md`, the job's entry). Synthetic data.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import marks, rebalance
from agent_hub.http import timing
from tests.platform.hub.capacity.test_balance_moves import calm, marked, tasks
from tests.platform.hub.capacity.test_moves import ROOM, SHORT
from tests.platform.hub.capacity.test_rebalance_audit_lock import scene
from tests.platform.hub.capacity.test_stuck import STUCK, Rule, waits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.test_head_read_installation_lock_timing import _HELD, HOLD_SECONDS, Holder, _while_held

__all__ = ["scene"]

BOUND = 0.100
"""ADR-1191 section 1: every statement within 100 ms, each single one."""
ROUNDS = 10
"""Whole rounds of the job per kind, each sent into a hold."""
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
    "no_room": _no_room,
    "balance": _balance,
}
"""The kinds of work of the job (module docstring): the scene's work and whether a round has done it."""


def _held(probe: Any) -> bool:
    """Another transaction holds the global audit lock now."""
    key = AUDIT_LOCK & 0xFFFFFFFFFFFFFFFF
    found = probe.execute(_HELD, (key >> 32, key & 0xFFFFFFFF)).fetchone()
    return bool(found is not None and found[0])


def _figures(found: timing.Timings, kind: str, rounds: list[float], lines: list[str]) -> tuple[int, float]:
    """The job's statements of one kind: the number over the bound and the slowest, in ms; the lines name every shape,
    slowest first."""
    statements = [item for item in found.snapshot().statements if item.owner == OWNER]
    assert statements, f"{kind}: no statement of the job was recorded"
    over = sum(item.over for item in statements)
    slowest = max(item.largest for item in statements) * 1000
    lines.append(
        f"{kind}: {len(rounds)} rounds, slowest round {max(rounds) * 1000:.1f} ms, slowest statement {slowest:.1f} ms,"
        f" {over} statements over 100 ms"
    )
    for item in sorted(statements, key=lambda statement: -statement.largest)[:5]:
        lines.append(
            f"{kind}: {item.shape.text[:70]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms, {item.over} over"
        )
    return over, slowest


@pytest.mark.timing
@pytest.mark.timeout(600)
@pytest.mark.parametrize("kind", list(KINDS))
def test_the_job_waits_for_no_audit_lock_of_another_transaction(
    scene: Rule, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    done = KINDS[kind](scene)
    assert not done()
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    lines: list[str] = []
    rounds: list[float] = []
    within = 0
    holder = Holder(migrated_db, AUDIT_LOCK)
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as probe, holder:
        for _ in range(ROUNDS):
            _while_held(probe)
            hold = holder.holds
            begun = time.perf_counter()
            with timing.attributed(JOB):
                rebalance.run(scene.context)
            rounds.append(time.perf_counter() - begun)
            # the round began and ended within one hold: it met only that hold
            if holder.holds == hold and _held(probe) and not done():
                within += 1
    over, slowest = _figures(found, kind, rounds, lines)
    lines.append(
        f"{kind}: {within} rounds wholly within one hold; {holder.holds} holds of {HOLD_SECONDS * 1000:.0f} ms"
    )
    print("\n".join(lines))
    assert over == 0, lines
    assert slowest <= BOUND * 1000, lines
    assert within >= 1, lines
    rebalance.run(scene.context)  # without a holder the next round does the work
    assert done(), lines
