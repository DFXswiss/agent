"""U-HUB-coordinator-audit-lock (ADR-1191): `coordinator.sweep` waits for no other audited write of the hub. A decision
that orders a job while another transaction holds the global audit lock is left to the next pass whole."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from tests.platform.hub.coordinator.test_coordinator import _now, _on, _pull, _session, _state, _sweep
from tests.platform.hub.lock_waits import while_audit_held
from tests.platform.hub.operations.support import Ops


def test_a_decision_beside_a_held_audit_lock_is_made_by_the_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("agent_hub.audit.steps.STEP_RETRY_SECONDS", 0.02, raising=False)
    now = _now(ops)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    with caplog.at_level(logging.ERROR, logger="agent_hub.coordinator"):
        assert while_audit_held(ops.hub.pool, lambda: _sweep(ops, now)) == 0
    assert caplog.records == []  # a held lock is no failure of the decision
    assert _state(ops, task).order is None
    later = now + timedelta(minutes=1)
    assert _sweep(ops, later) == 1
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == "review_1"
    # a pass that changes nothing takes no lock at all
    assert while_audit_held(ops.hub.pool, lambda: _sweep(ops, later + timedelta(seconds=1))) == 0
