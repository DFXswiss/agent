"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the costly case of the question whether a device opens
an organization's further records of the second program (`shared.TAKES_FURTHER`) answers within 100 ms for every single
call: `DEVICES` devices of the organization that all announced the feature, each assigned to `WORKGROUPS` workgroups of
other organizations alone, on the organization's records and the volume of `test_org_program_records_timing` (its
fixture `devices_elsewhere`). Split from that file so each file stays within one part of the job `timing`
(`scripts/affected_tests.py`, `TIMING_SECONDS`). Every statement the hub runs over the bound fails the test by itself
(`tests/platform/hub/statement_budget.py`). Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import pytest

from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.http import timing
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_org_program_records_timing import DEVICES, _report, alone, devices_elsewhere, free
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.models.test_review_child_timing import RUNTIME, TRIES, _other_device, _slowest, bound, estate
from tests.platform.hub.quiet import quiet

__all__ = ["alone", "bound", "devices_elsewhere", "estate", "free"]

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]


def test_the_question_answers_within_100_ms_while_every_device_that_opens_them_works_elsewhere(
    keys: Keys, devices_elsewhere: list[str], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The costly case of `shared.TAKES_FURTHER`: every device of the organization announced the feature, so the
    statement probes each of them to the end - its 200 assignments, all in other organizations, then its certificate as
    a central executor, which runs no session. Nothing lets it stop early; with it a reviewer's request."""
    _accepted(monkeypatch, accepted=True)
    assert len(devices_elsewhere) >= DEVICES
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER)
    asked: list[bool] = []
    ops, review = keys.bill.meter.ops, {"child_model": ASTRA, "child_profile": "review"}

    def ask() -> None:
        with keys.hub.pool.connection() as connection:
            asked.append(bool(shared.taking_further(connection, [desk.org])))

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    figures = {"taking_further (300 devices with the feature, 60,000 assignments elsewhere)": _slowest(ask)}
    at_hub = timing.Timings()
    with monkeypatch.context() as patched:
        patched.setattr(timing, "TIMINGS", at_hub)
        figures["POST /v1/device/operations subagent.request (every device with the feature elsewhere)"] = _slowest(
            register
        )
    # which statement of the request takes longest (V33)
    for item in sorted(at_hub.snapshot().statements, key=lambda found: -found.largest)[:3]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count} {item.owner}: {item.shape.text[:150]}")
    assert keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at)"
            " SELECT unnest(%s::uuid[]), 1, %s, %s",
            (devices_elsewhere, bytes(64), keys.hub.clock()),
        )
    quiet(migrated_db, "hub.central_certificate")
    figures["taking_further (300 central executors, 60,000 assignments elsewhere)"] = _slowest(ask)
    assert asked == [False] * 2 * TRIES
    _report(figures)
