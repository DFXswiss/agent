"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the device's report that it refused a review child for lack of
capacity while no device of its program takes the attempt (`child_retry.start` with `_fallback`, `_operation_of`, the
attempt on the base's model and its record) answers within 100 ms each, sent as the device sends it: one
`session_transition` item of `POST /v1/device/outbox` through the hub app, measured by the caller and at the hub
(ADR-1191 section 2), at the volume of `test_review2_fallback_timing` (the volume of `test_review_child_timing` with its
fallbacks of other tasks). Split from that file so each file stays within one part of the job `timing`
(`scripts/affected_tests.py`, `TIMING_SECONDS`). Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review2_fallback_timing import _accepted, _at_hub, _print, fallbacks
from tests.platform.hub.models.test_review_child_timing import BOUND, RUNTIME, TRIES, _other_device, bound, estate

__all__ = ["bound", "estate", "fallbacks"]

pytestmark = pytest.mark.timing


@pytest.mark.usefixtures("fallbacks")
def test_the_refusal_of_a_review_child_that_falls_back_answers_within_100_ms(
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    migrated_db: HubDatabase,
    central_images: Switched,
) -> None:
    """The device refused review children of the preferred model for lack of capacity, and no device of the program
    takes their attempts: each attempt is an ordinary child on the base's model and records the fallback
    (`child_retry.start`); each single report is a `POST /v1/device/outbox` through the hub app, timed by the caller
    and at the hub, every statement of its route held to the bound."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    _accepted(monkeypatch)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, SUBAGENT_RETRY, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, SUBAGENT_RETRY)
    ops = keys.bill.meter.ops
    children: list[str] = []
    for _ in range(TRIES):
        body = {**ops.request(session, "subagent.request"), "child_model": "gpt-6.3-astra", "child_profile": "review"}
        response = ops.register(body)
        assert response.status_code == 200, response.text
        child = str(response.json()["child_session_id"])
        keys.bill.scene.sessions[child] = (task, desk.wg)
        desk.walk(child, "vm_assigning", device=keys.issuer)
        children.append(child)
    # the second program runs nowhere any more: every attempt falls back
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, SUBAGENT_RETRY], keys.issuer.id
    )
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CAPACITY_MOVE],
        keys.device.id,
    )
    caplog.clear()
    statements = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", statements)
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    found: list[float] = []
    for child in children:
        body = {
            "session_id": child,
            "state": "failed",
            "reason": "capacity_exhausted",
            "at": format_time(keys.hub.clock() - timedelta(seconds=0.04)),
        }
        with contracts_after():
            started = time.perf_counter()
            result = keys.status("session_transition", body, keys.issuer)
            found.append(time.perf_counter() - started)
        assert result == ("ok", None), result
    attempts = keys.rows(
        "SELECT count(*) FROM hub.session WHERE retry_of = ANY(%s::uuid[]) AND requested_model = 'claude-fable-5-2'",
        children,
    )
    assert attempts == [(TRIES,)]
    figures: dict[str, Any] = {"POST /v1/device/outbox refusal (review child, attempt falls back)": found}
    _print(figures)
    hub = _at_hub(caplog).get("POST /v1/device/outbox", [])
    print(f"\nE-87 hub POST /v1/device/outbox: every call (ms, statements, db ms) {hub}")
    owned = [item for item in statements.snapshot().statements if "device/outbox" in item.owner]
    for item in sorted(owned, key=lambda kept: -kept.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:150]}")
    assert len(hub) == TRIES  # one request of the hub per report
    assert max(found) < BOUND, figures
    assert all(call[0] < BOUND * 1000 for call in hub), hub
    assert owned
    assert all(item.largest < BOUND for item in owned), [
        item.shape.text[:80] for item in owned if item.largest >= BOUND
    ]
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none
