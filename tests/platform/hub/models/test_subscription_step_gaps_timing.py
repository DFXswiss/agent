"""U-HUB-subscriptions (timing, ADR-1191; migration 20261226092037_subscription_step_gap): `POST /v1/device/outbox`
with a `quota` item of a further subscription answers within the maximum, and every statement of it within the maximum,
when the sample before it lies 7, 30 or 90 days back - the case of the merge blocker of #2448, where the request wrote
every kept step of the gap (up to 1,352 rows). Each step of the job `subscriptions.fill_gaps` (`steps.fill_gap`), which
then writes the rest of the steps of one record, stays within the maximum as well, and so does every statement of it. So
does every statement of the pruning of old samples (`history.prune`, the job `subscriptions.prune_history`), which
probes the gap table for each old sample.

Each case has ten records of its own: their sample before the gap is kept through the write path
(`history.store_sample`) with every step written, the readings after it are the timed requests, one per record.

Every request is timed by the hub itself: its own request measurement (`agent_hub.http.timing.TIMINGS.request`, the
figure of `Server-Timing`) and its own timer of each statement (`TIMINGS.statement`); the job step is timed around its
transaction. `tests/platform/hub/statement_budget.py` fails the test on any statement of the hub over the maximum
besides. With `AGENT_HUB_STEPS_UNBOUNDED` (the figure "before" of docs/platform/hub-call-inventory/F-PR2792.md; never
set in CI) the request writes the whole gap again as before the bound (`steps.LIVE` beyond any gap), and the test only
prints its figures."""

from __future__ import annotations

import os
import random
import time
from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import maximum, timing
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, steps
from tests.platform.hub.models.steps_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.models.test_subscription_steps import _record_sample, _store
from tests.platform.hub.usage.support import window

UNBOUNDED = os.environ.get("AGENT_HUB_STEPS_UNBOUNDED") is not None
"""The measurement of the figure before the bound (module docstring); never set in CI."""
BOUND = maximum.of_seconds("POST /v1/device/outbox")
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
GAPS = (7, 30, 90)
"""Days between the two samples."""
ROUNDS = 3
"""Rounds per gap, each with records of its own."""
RECORDS = 10


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[str, float]]]:
    """What the hub's own measurement records: each request (`<method> <route>`, seconds) and each statement
    (`<owner> <statement shape>`, seconds), from the moment the test clears it on."""
    found: dict[str, list[tuple[str, float]]] = {"requests": [], "statements": []}
    request, statement = timing.TIMINGS.request, timing.TIMINGS.statement

    def on_request(method: str, route: str, kind: str, seconds: float) -> None:
        found["requests"].append((f"{method} {route}", seconds))
        request(method, route, kind, seconds)

    def on_statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        found["statements"].append((f"{owner} {shape.digest} {shape.text[:90]}", seconds))
        statement(owner, shape, seconds, *limit)

    monkeypatch.setattr(timing.TIMINGS, "request", on_request)
    monkeypatch.setattr(timing.TIMINGS, "statement", on_statement)
    return found


def _timed_pruning(keys: Keys, captured: dict[str, list[tuple[str, float]]]) -> str:
    """One pass of the job subscriptions.prune_history a day after the clock, whose statement probes the gap table
    for every old sample (`history.PRUNE_OWN`): the samples before the gaps of 90 days go. Its line, starting with `OVER
    ` when a statement took the maximum or more."""
    captured["statements"].clear()
    with transaction(keys.hub.pool) as connection:
        removed = history.prune(connection, keys.hub.clock() + timedelta(days=1))
    assert removed >= RECORDS * ROUNDS
    ranked = sorted(captured["statements"], key=lambda item: -item[1])
    text = f"STEP-GAP PRUNE: {removed} samples, statements {len(ranked)}, slowest" + "".join(
        f" | {item[1] * 1000:.1f} ms {item[0][:70]}" for item in ranked[:2]
    )
    return f"OVER {text}" if ranked and ranked[0][1] >= BOUND else text


def _timed_reading(
    keys: Keys, captured: dict[str, list[tuple[str, float]]], rng: random.Random, record: str, at: datetime
) -> tuple[str, bool]:
    """One push of a reading of `record` at `at`: its line, and whether the request or a statement of it took the
    maximum or more."""
    meter = keys.bill.meter
    resets = format_time(meter.hub.clock() + timedelta(minutes=rng.randint(5, 300)))
    windows = [window("five_hour", rng.randint(0, 100), resets), window("seven_day", rng.randint(0, 100))]
    body = {
        **meter.quota_body(meter.scene.writer.id, *windows, fetched=format_time(at)),
        "subscription_id": record,
    }
    captured["requests"].clear()
    captured["statements"].clear()
    answer = meter.push("quota", body, meter.low)
    assert answer.status_code == 200, answer.text
    assert answer.json()["results"][0]["status"] == "ok", answer.text
    [(route, took)] = [item for item in captured["requests"] if item[0].endswith("/outbox")]
    ranked = sorted(captured["statements"], key=lambda item: -item[1])
    samples = "SELECT count(*) FROM hub.subscription_sample WHERE credential_id = %s AND at = %s"
    assert meter.rows(samples, record, at) == [(1,)]
    text = (
        f"{route} {took * 1000:.1f} ms, header {answer.headers.get('server-timing')},"
        f" statements {len(ranked)} ({sum(item[1] for item in ranked) * 1000:.1f} ms), slowest"
        + "".join(f" | {item[1] * 1000:.1f} ms {item[0][:70]}" for item in ranked[:2])
    )
    return text, took >= BOUND or ranked[0][1] >= BOUND


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_a_reading_after_a_gap_and_each_job_step_answer_within_the_maximum(
    keys: Keys,
    captured: dict[str, list[tuple[str, float]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if UNBOUNDED:
        monkeypatch.setattr(steps, "LIVE", 10**9)
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(2792)
    lines: list[str] = []
    over: list[str] = []
    for days in GAPS:
        for turn in range(ROUNDS):
            records = [_further(meter, writer) for _ in range(RECORDS)]
            clock = meter.hub.clock()
            # the first within the retention of 90 days (`history.RETENTION`)
            first = bucket_start(clock) - timedelta(days=days) + timedelta(minutes=10, seconds=20)
            second = bucket_start(clock) - timedelta(seconds=290)
            # the samples before the gap, as the write path keeps them, all their steps written
            for record in records:
                assert _store(keys, record, writer.id, first, _record_sample(rng, first, meter.low.id), drain=False)
            drained(keys.hub)
            for record in records:
                text, slow = _timed_reading(keys, captured, rng, record, second)
                lines.append(f"STEP-GAP {'unbounded' if UNBOUNDED else 'bounded'} gap={days}d round={turn}: {text}")
                if slow:
                    over.append(lines[-1])
            gaps = meter.rows(
                "SELECT count(*) FROM hub.subscription_step_gap WHERE credential_id = ANY(%s::uuid[])", records
            )
            assert gaps == [(0 if UNBOUNDED else RECORDS,)]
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
