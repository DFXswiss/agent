"""U-HUB-subscriptions (timing, ADR-1191; migration 20261226092037_subscription_step_gap): `POST /v1/device/outbox`
with one `operator_quota` snapshot of ten token files of a platform device answers within 100 ms, and every statement
of it within 100 ms, when the snapshot before it lies 7, 30 or 90 days back - the case of the merge blocker of #2448,
where the request wrote every kept step of the gap of each file (up to 1,352 rows per file). Each step of the job
`subscriptions.fill_gaps` (`steps.fill_gap`), which then writes the rest of the steps of one file, stays within 100 ms
as well, and so does every statement of it. So does every statement of the pruning of old samples
(`history.prune`, the job `subscriptions.prune_history`), which probes the gap tables for each old sample.

Each case has ten token files of its own: their snapshot before the gap is kept through the write path
(`history.record_operator`) with every step written, the snapshot after it is the timed request. The clock moves by
5 minutes before each case, as the hub keeps no snapshot of a device older than the stored one.

Every request is timed by the hub itself: its own request measurement (`agent_hub.http.timing.TIMINGS.request`, the
figure of `Server-Timing`) and its own timer of each statement (`TIMINGS.statement`); the job step is timed around its
transaction. `tests/platform/hub/statement_budget.py` fails the test on any statement of the hub over 100 ms besides.
With `AGENT_HUB_STEPS_UNBOUNDED` (the figure "before" of docs/platform/hub-call-inventory/F-PR2792.md; never set in
CI) the request writes the whole gap again as before the bound (`steps.LIVE` beyond any gap), and the test only prints
its figures."""

from __future__ import annotations

import os
import random
import time
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, steps
from tests.platform.hub.models.steps_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_step_gaps import _entry

UNBOUNDED = os.environ.get("AGENT_HUB_STEPS_UNBOUNDED") is not None
"""The measurement of the figure before the bound (module docstring); never set in CI."""
BOUND = timing.BUDGET_SECONDS
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
GAPS = (7, 30, 90)
"""Days between the two snapshots."""
ROUNDS = 3
"""Snapshots per gap, each of ten token files of their own."""
FILES = 10


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[str, float]]]:
    """What the hub's own measurement records: each request (`<method> <route>`, seconds) and each statement
    (`<owner> <statement shape>`, seconds), from the moment the test clears it on."""
    found: dict[str, list[tuple[str, float]]] = {"requests": [], "statements": []}
    request, statement = timing.TIMINGS.request, timing.TIMINGS.statement

    def on_request(method: str, route: str, kind: str, seconds: float) -> None:
        found["requests"].append((f"{method} {route}", seconds))
        request(method, route, kind, seconds)

    def on_statement(owner: str, shape: timing.Shape, seconds: float) -> None:
        found["statements"].append((f"{owner} {shape.digest} {shape.text[:90]}", seconds))
        statement(owner, shape, seconds)

    monkeypatch.setattr(timing.TIMINGS, "request", on_request)
    monkeypatch.setattr(timing.TIMINGS, "statement", on_statement)
    return found


def _timed_pruning(keys: Keys, captured: dict[str, list[tuple[str, float]]]) -> str:
    """One pass of the job subscriptions.prune_history a day after the clock, whose statements probe the gap tables
    for every old sample (`history.PRUNE_OWN`, `history.PRUNE_OPERATOR`): the samples before the gaps of 90 days go.
    Its line, starting with `OVER ` when a statement took 100 ms or more."""
    captured["statements"].clear()
    with transaction(keys.hub.pool) as connection:
        removed = history.prune(connection, keys.hub.clock() + timedelta(days=1))
    assert removed >= FILES * ROUNDS
    ranked = sorted(captured["statements"], key=lambda item: -item[1])
    text = f"STEP-GAP PRUNE: {removed} samples, statements {len(ranked)}, slowest" + "".join(
        f" | {item[1] * 1000:.1f} ms {item[0][:70]}" for item in ranked[:2]
    )
    return f"OVER {text}" if ranked and ranked[0][1] >= BOUND else text


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_a_snapshot_of_ten_token_files_after_a_gap_and_each_job_step_answer_within_100_ms(
    keys: Keys,
    captured: dict[str, list[tuple[str, float]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if UNBOUNDED:
        monkeypatch.setattr(steps, "LIVE", 10**9)
    keys.bill.platform(keys.issuer)
    meter = keys.bill.meter
    rng = random.Random(2792)
    lines: list[str] = []
    over: list[str] = []
    for days in GAPS:
        for turn in range(ROUNDS):
            labels = [f"seat-{days}-{turn}-{index}" for index in range(FILES)]
            # each snapshot of the device newer than the one before: the hub keeps no older one (`models.outbox`)
            keys.hub.clock.advance(300)
            clock = meter.hub.clock()
            # whole seconds, the first within the retention of 90 days (`history.RETENTION`)
            first = bucket_start(clock) - timedelta(days=days) + timedelta(minutes=10, seconds=20)
            second = bucket_start(clock) - timedelta(seconds=290)
            # the snapshot before the gap: its samples as the write path keeps them, all its steps written
            with transaction(keys.hub.pool) as connection:
                old = [_entry(rng, label, first) for label in labels]
                history.record_operator(connection, UUID(keys.issuer.id), old, first)
            drained(keys.hub)
            body = {"at": format_time(second), "subscriptions": [_entry(rng, label, second) for label in labels]}
            captured["requests"].clear()
            captured["statements"].clear()
            answer = meter.push("operator_quota", body, keys.issuer)
            assert answer.status_code == 200, answer.text
            assert answer.json()["results"][0]["status"] == "ok", answer.text
            stored = meter.rows(
                "SELECT count(*) FROM hub.operator_sample WHERE device_id = %s AND label = ANY(%s) AND at = %s",
                keys.issuer.id,
                labels,
                second,
            )
            assert stored == [(FILES,)]
            gaps = meter.rows("SELECT count(*) FROM hub.operator_step_gap WHERE device_id = %s", keys.issuer.id)
            assert gaps == [(0 if UNBOUNDED else FILES,)]
            [(route, took)] = [item for item in captured["requests"] if item[0].endswith("/outbox")]
            ranked = sorted(captured["statements"], key=lambda item: -item[1])
            text = (
                f"STEP-GAP {'unbounded' if UNBOUNDED else 'bounded'} gap={days}d round={turn} files={FILES}:"
                f" {route} {took * 1000:.1f} ms, header {answer.headers.get('server-timing')},"
                f" statements {len(ranked)} ({sum(item[1] for item in ranked) * 1000:.1f} ms), slowest"
                + "".join(f" | {item[1] * 1000:.1f} ms {item[0][:70]}" for item in ranked[:2])
            )
            lines.append(text)
            if took >= BOUND or ranked[0][1] >= BOUND:
                over.append(text)
            while True:
                captured["statements"].clear()
                started = time.perf_counter()
                with transaction(keys.hub.pool) as connection:
                    written = steps.fill_gap(connection)
                took = time.perf_counter() - started
                if written is None:
                    break
                ranked = sorted(captured["statements"], key=lambda item: -item[1])
                text = (
                    f"STEP-GAP JOB gap={days}d round={turn}: fill_gap {took * 1000:.1f} ms, {written} rows,"
                    f" statements {len(ranked)} ({sum(item[1] for item in ranked) * 1000:.1f} ms), slowest"
                    + "".join(f" | {item[1] * 1000:.1f} ms {item[0][:70]}" for item in ranked[:2])
                )
                lines.append(text)
                if took >= BOUND or (ranked and ranked[0][1] >= BOUND):
                    over.append(text)
    lines.append(_timed_pruning(keys, captured))
    over += [text for text in lines[-1:] if text.startswith("OVER ")]
    print("".join(f"\n{text}" for text in lines))
    if not UNBOUNDED:
        assert over == [], over
