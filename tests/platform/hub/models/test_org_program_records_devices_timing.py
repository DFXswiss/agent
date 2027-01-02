"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the question whether a device opens an organization's
further records of the second program (`shared.TAKES_FURTHER`) and the calls that ask it answer within the maximum for
every single call, with `DEVICES` devices assigned to `WORKGROUPS` workgroups of the organization each, of which none -
every deployment before the runner's part - or every one opens further records, on the organization's records and the
volume of `test_org_program_records_timing` (its fixture `assigned_devices`). Split from that file so each file fits
a run of its own. Every statement the hub runs over the
bound fails the test by itself (`tests/platform/hub/statement_budget.py`). Marked `timing`: it runs only in a
measuring run."""

from __future__ import annotations

import pytest

from agent_hub.agents import review2_fallback
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_org_program_records_timing import _report, alone, assigned_devices, free
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.models.test_review_child_timing import RUNTIME, TRIES, _other_device, _slowest, bound, estate
from tests.platform.hub.quiet import quiet

__all__ = ["alone", "assigned_devices", "bound", "estate", "free"]

pytestmark = [pytest.mark.timing, pytest.mark.usefixtures("estate")]


def test_the_question_whether_a_device_opens_further_records_answers_within_the_maximum(
    keys: Keys, assigned_devices: None, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`shared.TAKES_FURTHER` over 60,000 assignments of the organization, while no device announced the feature - every
    deployment before the runner's part, where the statement finds nothing to stop at - and once every one did; and the
    calls that ask it for an organization with 200 further records no device opens."""
    _accepted(monkeypatch, accepted=True)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER)
    asked: list[bool] = []
    named: list[dict[str, dict[str, str]]] = []
    ops, review = keys.bill.meter.ops, {"child_model": ASTRA, "child_profile": "review"}

    def ask() -> None:
        with keys.hub.pool.connection() as connection:
            asked.append(shared.takes_further(connection, desk.org))

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    def unstartable() -> None:
        with keys.hub.pool.connection() as connection:
            named.append(review2_fallback.of_tasks_and_models(connection, [task])[1])

    def read(path: str) -> None:
        response = keys.bill.scene.reader.browser.get(path)
        assert response.status_code == 200, response.text

    # the row the job `models.lists` keeps, which the request reads (ADR-5092)
    assert stored_models(keys.hub, keys.bill.scene.reader, desk.org).status_code == 200
    figures = {
        "takes_further (60,000 assignments, no device)": _slowest(ask),
        "POST /v1/device/operations subagent.request (no device opens the records)": _slowest(register),
        # the read of `GET /v1/device/state` for the tasks of its device; the route itself is measured by
        # `test_org_program_records_review2_timing.py`
        "review2_fallback.of_tasks_and_models (no device opens the records)": _slowest(unstartable),
        "GET /v1/orgs/{org}/models (no device opens the records)": _slowest(
            lambda: read(f"/v1/orgs/{desk.org}/models")
        ),
        "GET /v1/me/subscriptions (no device opens the records)": _slowest(lambda: read("/v1/me/subscriptions")),
        "GET /v1/me/subscriptions/summary (no device opens the records)": _slowest(
            lambda: read("/v1/me/subscriptions/summary")
        ),
    }
    assert asked == [False] * TRIES
    assert [set(item) for item in named] == [{task}] * TRIES
    assert keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
    with migrated_db.admin() as admin:
        admin.execute("UPDATE hub.device SET features = array_append(features, %s)", (PROGRAM_RECORDS,))
    quiet(migrated_db, "hub.device")
    asked.clear()
    figures["takes_further (60,000 assignments, every device)"] = _slowest(ask)
    assert asked == [True] * TRIES
    _report(figures)
