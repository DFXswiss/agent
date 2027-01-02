"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the requests of a review 2 over an organization's 201
records of the second program answer within the maximum for every single call - `subagent.request` of the reviewer, the
device state of the reviewer's device, the model picker and "My subscriptions" of a member - on the organization's
records and the volume of `test_org_program_records_timing` (its fixture `free`). Split from that file so each file
fits a run of its own. Every statement the hub runs
over the bound fails the test by itself (`tests/platform/hub/statement_budget.py`). Marked `timing`: it runs only in a
measuring run."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.http import timing
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_access import _settings
from tests.platform.hub.models.test_org_program_records_timing import _own_used_up, _report, free
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, _desk, _obeying, _pooled
from tests.platform.hub.models.test_review2_fallback_timing import _at_hub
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


def test_the_requests_of_a_review_2_over_201_program_records_answer_within_the_maximum(
    keys: Keys, free: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`subagent.request` of the reviewer - on the one free record, and falling back once that is used up as well -, the
    device state of the reviewer's device, the model picker and "My subscriptions" of a member. The hub's own figures of
    the first two and of their statements (ADR-1191 section 2) are printed and held to the bound as well."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    desk = _desk(keys)
    _pooled(keys)
    # the writer's setting lets the reviewer cross from the own subscription, so the decision reads every record
    _settings(keys, own_to_dfx=True)
    _obeying(keys, CAPACITY_MOVE, RUNTIME, PROGRAM_RECORDS)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, PROGRAM_RECORDS)
    ops = keys.bill.meter.ops
    review = {"child_model": "gpt-6.3-astra", "child_profile": "review"}

    def register() -> None:
        response = ops.register({**ops.request(session, "subagent.request"), **review})
        assert response.status_code == 200, response.text

    def read(path: str) -> Any:
        response = keys.bill.scene.reader.browser.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    caplog.clear()
    statements = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", statements)
    figures = {"POST /v1/device/operations subagent.request (201 records)": _slowest(register)}
    children = keys.rows(
        "SELECT a.key FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
        " WHERE s.parent_session_id = %s",
        session,
    )
    assert children == [(free,)] * TRIES
    figures["GET /v1/device/state (201 records)"] = _slowest(lambda: keys.bill.meter.state(keys.issuer))
    # the row the job `models.lists` keeps, which the request reads (ADR-5092)
    assert stored_models(keys.hub, keys.bill.scene.reader, desk.org).status_code == 200
    figures["GET /v1/orgs/{org}/models (201 records)"] = _slowest(lambda: read(f"/v1/orgs/{desk.org}/models"))
    listed: list[Any] = []
    figures["GET /v1/me/subscriptions (201 records)"] = _slowest(lambda: listed.append(read("/v1/me/subscriptions")))
    records = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", desk.org
    )
    assert all(record in str(listed[-1]) for (record,) in records)
    figures["GET /v1/me/subscriptions/summary (201 records)"] = _slowest(lambda: read("/v1/me/subscriptions/summary"))
    # now every record is used up, and so is the owner's own subscription, which the walk would take next
    keys.execute("UPDATE hub.access_limit SET ended_at = NULL WHERE access_key = %s", free)
    _own_used_up(keys)
    figures["POST /v1/device/operations subagent.request (201 records, fallback)"] = _slowest(register)
    assert keys.rows("SELECT DISTINCT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("quota",)]
    hub = _at_hub(caplog)
    for route, calls in hub.items():
        print(f"\nE-87 hub {route}: every call (ms, statements, db ms) {calls}")
    owned = [item for item in statements.snapshot().statements if "/v1/" in item.owner]
    for item in sorted(owned, key=lambda found: -found.largest)[:6]:
        print(f"\nE-87 statement {item.largest * 1000:.1f} ms x{item.count} {item.owner}: {item.shape.text[:150]}")
    _report(figures)
    assert {route: len(calls) for route, calls in hub.items()} == {
        "POST /v1/device/operations": 2 * TRIES,
        "GET /v1/device/state": TRIES,
    }
    assert all(call[0] < BOUND * 1000 for calls in hub.values() for call in calls), hub
    assert owned
    assert all(item.largest < BOUND for item in owned)
