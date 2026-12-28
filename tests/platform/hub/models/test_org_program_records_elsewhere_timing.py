"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the costly case of the question whether a device opens
an organization's further records of the second program (`shared.TAKES_FURTHER`) answers within 100 ms for every single
call: `DEVICES` devices of the organization that all announced the feature, each assigned to `WORKGROUPS` workgroups of
other organizations alone, on the organization's records and the volume of `test_org_program_records_timing` (its
fixture `devices_elsewhere`). Split from that file so each file stays within one part of the job `timing`
(`scripts/affected_tests.py`, `TIMING_SECONDS`). Every statement the hub runs over the bound fails the test by itself
(`tests/platform/hub/statement_budget.py`). Marked `timing`: CI runs it without coverage tracing.

The bound is judged only by a measuring run (ADR-3753). The answer itself is judged in every test run as well, for two
such devices (`test_devices_that_work_elsewhere_or_run_no_session_open_no_further_record`)."""

from __future__ import annotations

import pytest

from agent_hub.agents import review2_fallback
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.http import timing
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_org_program_records import _model, _reasons, _reviewers
from tests.platform.hub.models.test_org_program_records_timing import (
    _FLEET,
    DEVICES,
    _load,
    _report,
    alone,
    devices_elsewhere,
    free,
)
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child import ASTRA, FABLE, _accepted
from tests.platform.hub.models.test_review_child_org import _child
from tests.platform.hub.models.test_review_child_timing import RUNTIME, TRIES, _other_device, _slowest, bound, estate
from tests.platform.hub.quiet import quiet

__all__ = ["alone", "bound", "devices_elsewhere", "estate", "free"]


def test_devices_that_work_elsewhere_or_run_no_session_open_no_further_record(
    keys: Keys, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two devices of the organization announced the feature, but work in workgroups of other organizations alone: none
    opens the organization's further record, so a reviewer falls back for want of a subscription. One of them assigned
    to a workgroup of the organization opens it, and does not once it is a central executor, which runs no session."""
    session, ops, primary, _further = _reviewers(keys, monkeypatch, announced=False)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", primary)
    desk, now = _desk(keys), keys.hub.clock()
    _load(
        keys, _FLEET, org=desk.org, now=now, devices=2, workgroups=2, device=keys.device.id, feature=PROGRAM_RECORDS,
        elsewhere=True,
    )  # fmt: skip
    with migrated_db.admin() as admin:
        made = admin.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id <> ALL(%s::uuid[]) AND id IN"
            " (SELECT principal_id FROM hub.org_member WHERE org_id = %s) RETURNING id::text",
            (PROGRAM_RECORDS, [keys.device.id, keys.issuer.id], desk.org),
        ).fetchall()
    assert len(made) == 2

    def opened() -> bool:
        with keys.hub.pool.connection() as connection:
            return shared.takes_further(connection, desk.org)

    assert opened() is False
    assert _model(keys, _child(keys, ops, session)) == (None, FABLE)
    assert _reasons(keys) == [review2_fallback.CREDENTIAL]
    [device] = made[0]
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", desk.wg, device)
    assert opened() is True
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 1, %s, %s)",
            (device, bytes(64), now),
        )
    assert opened() is False


@pytest.mark.timing
@pytest.mark.usefixtures("estate")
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
            asked.append(shared.takes_further(connection, desk.org))

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    figures = {"takes_further (300 devices with the feature, 60,000 assignments elsewhere)": _slowest(ask)}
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
    figures["takes_further (300 central executors, 60,000 assignments elsewhere)"] = _slowest(ask)
    assert asked == [False] * 2 * TRIES
    _report(figures)
