"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the device's report that it refused a child for lack of
capacity and the reschedule sweep answer within 100 ms each at the volume of `test_review_child_timing` (its fixture
`estate`, an estimate of production's: no production row was read). Split from that file so each file stays within one
part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.scheduler import jobs
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child_timing import (
    BOUND,
    ROOM,
    RUNTIME,
    TRIES,
    _other_device,
    bound,
    estate,
)

__all__ = ["bound", "estate"]

pytestmark = pytest.mark.timing


@pytest.mark.usefixtures("estate")
def test_the_refusal_of_a_child_and_the_sweep_answer_within_100_ms_at_production_volume(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1882 (ADR-1191 section 6): the device's report that it refused a child for lack of capacity
    (`capacity_exhausted`, `agent_hub.sessions.child_retry.planned` with the child's own combination and the task's
    production-log read, the attempt with its combination, `device_for`) for an ordinary child and for a review child,
    each single report timed, and the reschedule sweep of the attempts that wait for a device that runs the program
    (`child_retry.candidates`)."""
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    desk = _desk(keys)
    _pooled(keys)
    features = [MODEL_ACCESS_ORDER, SUBAGENT_RETRY]
    _obeying(keys, SUBAGENT_RETRY, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    # the review children go to the other device (never their parent's); once it refused them, their attempts wait
    # for a device that runs the program other than their parent's and the refusing one (`child_retry.candidates`)
    _other_device(keys, *features)
    desk.set_capacity(keys.device, ROOM)  # the parent's device takes every ordinary child of the test
    devices = {keys.device.id: keys.device, keys.issuer.id: keys.issuer}
    ops = keys.bill.meter.ops
    figures: dict[str, list[float]] = {}
    # the review children first: once the other device refused children of the task, it takes none of the task for a
    # while, so the ordinary children that follow are placed on the parent's device and refused there
    for kind, extra in (
        ("review", {"child_model": "gpt-6.3-astra", "child_profile": "review"}),
        ("ordinary", {"child_model": "claude-fable-5-2"}),
    ):
        children: list[tuple[str, Any]] = []
        for _ in range(TRIES):
            response = ops.register({**ops.request(session, "subagent.request"), **extra})
            assert response.status_code == 200, response.text
            created = keys.rows(
                "SELECT id::text, device_id::text FROM hub.session WHERE parent_session_id = %s"
                " AND retry_of IS NULL AND state = 'requested' ORDER BY created_at DESC, id DESC LIMIT 1",
                session,
            )
            assert len(created) == 1, (kind, len(children), response.text)
            [(child, placed)] = created
            if kind == "review":
                assert placed == keys.issuer.id  # never on its parent's device (ADR-1882)
            keys.bill.scene.sessions[child] = (task, desk.wg)
            desk.walk(child, "vm_assigning", device=devices[placed])
            children.append((child, devices[placed]))
        found = []
        for child, runs_on in children:
            with contracts_after():
                started = time.perf_counter()
                desk.transition(child, "failed", "capacity_exhausted", device=runs_on)
                found.append(time.perf_counter() - started)
        figures[f"refusal capacity_exhausted ({kind} child)"] = found
    waiting = keys.rows(
        "SELECT count(*) FROM hub.session WHERE retry_of IS NOT NULL AND device_id IS NULL AND state = 'requested'"
    )[0][0]
    sweeps = []
    for _ in range(TRIES):
        started = time.perf_counter()
        jobs.sweep(keys.hub.app.state.hub)
        sweeps.append(time.perf_counter() - started)
    figures[f"reschedule sweep ({waiting} waiting attempts, whole sweep)"] = sweeps
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    # every statement of these calls stays within the budget: `statement_budget` fails the test otherwise (ADR-1191)
    assert all(max(found) < BOUND for name, found in figures.items() if name.startswith("refusal")), figures
