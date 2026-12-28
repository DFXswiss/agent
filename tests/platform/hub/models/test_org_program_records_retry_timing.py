"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the next attempt of a refused reviewer judges an
organization's 201 records of the second program again (`agent_hub.sessions.child_retry`) and answers within 100 ms for
every single call: in the device's report of the refusal, and in the sweep for each of `WAITING` waiting attempts, on
the organization's records and the volume of `test_org_program_records_timing` (its fixture `free`). Split from that
file so each file stays within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`). Every
statement the hub runs over the bound fails the test by itself (`tests/platform/hub/statement_budget.py`). Marked
`timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS, SUBAGENT_RETRY
from agent_hub.http import timing
from agent_hub.scheduler import load, reschedule
from agent_hub.sessions import child_retry
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _settings
from tests.platform.hub.models.test_org_program_records_timing import _load, _own_used_up, _report, free
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review2_fallback_timing import _at_hub
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.models.test_review_child_timing import (
    BOUND,
    RUNTIME,
    TRIES,
    _other_device,
    _slowest,
    bound,
    estate,
)

__all__ = ["bound", "estate", "free"]

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]

WAITING = 100
"""The reviewer attempts that wait without a device while the sweep is measured."""
_WAITING = """
WITH made AS (
  INSERT INTO hub.session SELECT (jsonb_populate_record(s, jsonb_build_object('id', overlay(gen_random_uuid()::text
    placing '7' from 15 for 1), 'device_id', NULL, 'placed_at', NULL, 'state', 'requested', 'agent_path', NULL))).*
  FROM hub.session s, generate_series(1, %(count)s) WHERE s.id = %(attempt)s RETURNING id)
INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id, created_at)
SELECT m.id, c.agent_program, c.provider_family, c.access_kind, c.model_id, c.created_at
FROM made m, hub.session_combination c WHERE c.session_id = %(attempt)s
"""
"""Copies of a placed attempt of a reviewer that wait without a device: the hub itself leaves one waiting only when its
model is no base's preferred one any more (`child_retry._fallback`)."""


def _refusals(keys: Keys, children: list[str]) -> list[float]:
    """The parent's device refuses each of the reviewers for lack of capacity, one report per request
    (`POST /v1/device/outbox`); the duration of each."""
    found = []
    for child in children:
        body = {
            "session_id": child,
            "state": "failed",
            "reason": "capacity_exhausted",
            "at": format_time(keys.hub.clock() - timedelta(seconds=0.04)),
        }
        with contracts_after():
            started = time.perf_counter()
            result = keys.status("session_transition", body, keys.device)
            found.append(time.perf_counter() - started)
        assert result == ("ok", None), result
    return found


def _attempts(keys: Keys, children: list[str]) -> list[tuple[str, str | None, str | None]]:
    """The next attempts of the reviewers: `(session, its own program, its device)`."""
    return [
        (str(row[0]), row[1], None if row[2] is None else str(row[2]))
        for row in keys.rows(
            "SELECT s.id, c.agent_program, s.device_id FROM hub.session s"
            " LEFT JOIN hub.session_combination c ON c.session_id = s.id WHERE s.retry_of = ANY(%s::uuid[])",
            children,
        )
    ]


def test_the_next_attempts_of_refused_reviewers_over_201_program_records_answer_within_100_ms(
    keys: Keys, free: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The device's report that it refused a reviewer (`child_retry.planned` judges the 201 records again): its attempt
    goes on on the one free record, and falls back with `quota` once that is used up. Then the sweep over `WAITING`
    waiting attempts that each need the feature no device but their parent's has, with the switch `child_anywhere` on
    (`waiting_candidates`) and off (`candidates`): the reads of one child, and every statement of whole passes, which
    no request runs (`tests/platform/hub/statement_budget.py` holds each of them to the bound as well)."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    _accepted(monkeypatch, accepted=True)
    desk = _desk(keys)
    _pooled(keys)
    # the writer's setting lets the reviewer cross from the own subscription, so the decision reads every record
    _settings(keys, own_to_dfx=True)
    _obeying(keys, SUBAGENT_RETRY, CAPACITY_MOVE, RUNTIME, PROGRAM_RECORDS)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, PROGRAM_RECORDS)
    ops, review = keys.bill.meter.ops, {"child_model": ASTRA, "child_profile": "review"}
    children: list[str] = []
    for _ in range(2 * TRIES):
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text
        child = str(response.json()["child_session_id"])
        # on its parent's device, so the other one, which refuses nothing, takes the attempt
        keys.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", keys.device.id, child)
        keys.bill.scene.sessions[child] = (task, desk.wg)
        desk.walk(child, "vm_assigning")
        children.append(child)
    caplog.clear()
    statements = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", statements)
    figures = {"POST /v1/device/outbox refusal (201 records)": _refusals(keys, children[:TRIES])}
    attempts = _attempts(keys, children[:TRIES])
    assert [item[1:] for item in attempts] == [("codex-app-server", keys.issuer.id)] * TRIES
    keys.execute("UPDATE hub.access_limit SET ended_at = NULL WHERE access_key = %s", free)
    _own_used_up(keys)
    figures["POST /v1/device/outbox refusal (201 records, fallback)"] = _refusals(keys, children[TRIES:])
    assert [item[1] for item in _attempts(keys, children[TRIES:])] == [None] * TRIES
    assert keys.rows("SELECT reason, count(*) FROM hub.review2_fallback WHERE task_id = %s GROUP BY 1", task) == [
        ("quota", TRIES)
    ]
    hub = _at_hub(caplog).get("POST /v1/device/outbox", [])
    print(f"\nE-87 hub POST /v1/device/outbox: every call (ms, statements, db ms) {hub}")
    owned = [item for item in statements.snapshot().statements if "device/outbox" in item.owner]
    for item in sorted(owned, key=lambda kept: -kept.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:150]}")
    _swept(keys, attempts[0][0], free, figures=figures, monkeypatch=monkeypatch)
    _report(figures)
    assert len(hub) == 2 * TRIES
    assert all(call[0] < BOUND * 1000 for call in hub), hub
    assert owned
    assert all(item.largest < BOUND for item in owned)


def _swept(
    keys: Keys, attempt: str, free: str, *, figures: dict[str, list[float]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep's part of the test above."""
    _load(keys, _WAITING, count=WAITING, attempt=attempt)
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", free)
    keys.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", PROGRAM_RECORDS, keys.issuer.id
    )
    waiting = "SELECT id FROM hub.session WHERE device_id IS NULL AND state = 'requested' AND retry_of IS NOT NULL"
    ids = [row[0] for row in keys.rows(waiting)]
    assert len(ids) == WAITING
    wg, now = UUID(_desk(keys).wg), keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        found = load.candidates(connection, wg, now, keys.hub.config.device_online_seconds)
        assert {keys.device.id, keys.issuer.id} <= {item.device_id for item in found}
        child = child_retry.waiting(connection, ids[0])
        assert child is not None
        own = child_retry.needed(connection, child.reviewer, now)
        assert own is not None
        assert own.needs == PROGRAM_RECORDS

        def on() -> None:
            read = child_retry.waiting(connection, ids[0])
            assert read is not None
            assert child_retry.waiting_candidates(connection, read, found, now) == []

        figures["child_retry.waiting + waiting_candidates (201 records)"] = _slowest(on)
        figures["child_retry.candidates (201 records, switch off)"] = _slowest(
            lambda: child_retry.candidates(connection, ids[0], found, now)
        )
    for anywhere in (True, False):
        monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
        passes, statements = [], timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", statements)
        for _ in range(3):
            started = time.perf_counter()
            assert reschedule.reschedule(keys.hub.app.state.hub, [wg]) == 0
            passes.append(round((time.perf_counter() - started) * 1000, 1))
        read = statements.snapshot().statements
        name = f"the sweep's statements ({WAITING} waiting reviewers, switch {'on' if anywhere else 'off'})"
        figures[name] = [max(item.largest for item in read)]
        count = sum(item.count for item in read)
        print(f"\nE-87 whole passes, no request: ms {passes}; {count} statements in {len(passes)} passes; {name}")
    assert len(keys.rows(waiting)) == WAITING
