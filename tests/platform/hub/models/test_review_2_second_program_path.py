"""ADR-1882 decision 4 end to end: one Review 2 of a first-program task on the accepted second program, from the
session's `subagent.request` to the merge gates (amendment of 2026-12-21).

`test_review_child` registers the hub's body directly, so a refusal on the device before the hub cannot show there; in
production the runner's formal check refused this request (`model_not_allowed`), and a child kept on its parent's
device started without its program (`model_not_served`). Here the request starts as the session writes it - the model
and the profile the coordinator's real Review 2 job names - and passes, in order:

1. the runner's real formal check with the packaged catalog (`agent_runner.operations.checks.check`);
2. the registration with the fields the runner sends for it (`child_model`, `child_profile`, set by the test from the
   checked request: the runner's `agent_runner.operations.register.build` and `pipeline._child_model` do not run) at
   the real hub: H4b, the child's own combination, its access order on the owner's own record of the family;
3. the placement on another device that runs the second program (`agent_hub.operations.placement.device_for`: not the
   parent's device, whose older runner would start the child without its program);
4. that device's state and the runner's parsing of it (`agent_runner.sessions.desired`, `program_fields`): the program
   and the model reach the runner's parser. The order passed to `agent_runner.model.ordered.model_of` is built by the
   test from the hub's row, and `model_of` returns the program's model without reading it, so this step is no check of
   the ordered access;
5. the hub's record of the child's model and the A38 record check against it (KONZEPT E-80,
   `agent_runner.github.a38_models`: provider, the label `GPT-6.3 Astra`, the model number);
6. the decision both merge gates take (the device's merge rule and the hub's auto-merge rule, `_gates`).

Simulated are only the facts `test_review_child` simulates: the release's acceptance, the owner's record of the family,
the devices' features, and `agent_hub.automerge.rules.policy.gates_take_decision`, which `_accepted` forces True - the
release's own value since the gates are central (`policy.GATE_WORK_MINIMUM` is 7, ADR-1932 amendment of
2026-12-22, pinned by `tests/platform/hub/automerge/rules/test_review2_gates_central.py`), forced so the path does not
depend on it.
Not part of it: the device's
start of the child (`agent_runner.subagents.remote` `_start`), the opening of the owner's record on the device
(`agent_runner.model.ordered._program_own`) and the guest's start of the second program."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.operations import placement
from agent_runner.github import a38_models
from agent_runner.model import ordered, orders
from agent_runner.operations import checks
from agent_runner.sessions.desired import desired_sessions, program_fields
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _order, _pinned, _record
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    _accepted,
    _gates,
    _instructed,
    _main,
    _record_of,
)
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.orgs.support import new_id
from tests.platform.runner.operations.test_checks import request as check_request

SUBAGENT = "subagent.request"
ROOM = {**CAPACITY, "vm_memory_budget_mib": 65536, "memory_free_mib": 3 * CHILD_NEED}
"""The capacity of a device with room for a child (`placement.room`), as the scene of `test_review_child` gives it."""


def test_one_review_2_runs_from_the_session_through_runner_and_hub_to_the_gates(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    # the parent's device has room and is the less occupied one: an ordinary child would stay with its parent
    desk = keys.bill.meter.desk
    desk.set_capacity(keys.device, ROOM)
    ops.occupy(keys.issuer, 2)
    # the session follows the coordinator's real Review 2 job
    model, profile = _instructed()
    assert (model, profile) == (ASTRA, "review")
    # 1. the runner's formal check passes it on to the hub
    params = {"purpose": "Review 2", "prompt": "Review pull request 7.", "model_id": model, "profile": profile}
    checked = checks.check(check_request(SUBAGENT, params))
    assert (checked["model_id"], checked["profile"]) == (ASTRA, "review")
    # 2. the registration as the runner sends it; the hub decides the reviewer of decision 4
    body: dict[str, Any] = {
        **ops.request(session, SUBAGENT),
        "child_model": checked["model_id"],
        "child_profile": checked["profile"],
    }
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert ops.operation(str(body["operation_id"]))[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]
    kind, source = _order(keys, child)[:2]
    assert (kind, source) == ("subscription", "own")
    # 3. placed on the other device that runs the second program: the parent's runner has not announced `child.program`
    assert answer.get("child_elsewhere") is True
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.issuer.id,)]
    # 4. that device's runner reads the child from its device state: the second program with the hub's model
    found = keys.state(keys.issuer)
    [desired] = [item for item in desired_sessions(found) if item.session_id == child]
    assert desired.parent_session_id == session
    assert desired.agent_program == CODEX
    assert desired.program is not None
    assert desired.program.model_id == ASTRA
    assert program_fields(desired)["agent_program"] == CODEX
    choice = ordered.model_of(None, desired, orders.Order(seq=1, kind=kind, source=source))
    assert (choice.access, choice.model_id) == ("subscription", ASTRA)
    # 5. the device reports the start on the model; the hub records it, and the review record is checked against it
    desk.walk(child, "vm_assigning", "prompt_delivering", device=keys.issuer)
    desk.transition(child, "working", device=keys.issuer, model_access="subscription", model_id=ASTRA)
    response = ops.fleet.client(ops.device).get(f"/v1/device/tasks/{task}")
    assert response.status_code == 200, response.text
    ran = [item["model_id"] for item in response.json()["sessions"] if item["depth"] > 0]
    assert ran == [ASTRA]
    assert a38_models.expected(ASTRA) == {"provider": "OpenAI", "model": "GPT-6.3 Astra", "model_number": ASTRA}
    reasons, permitted = a38_models.verdict(_record_of(ASTRA), ran)
    assert reasons == []
    assert permitted == sorted(["OpenAI", "GPT-6.3 Astra", ASTRA])
    # 6. both merge gates require the accepted model, from the parent's device state
    _gates(keys.state(keys.device), ASTRA)


@pytest.mark.parametrize("reads", [False, True], ids=["older-runner", "child-program"])
def test_a_review_child_of_a_task_with_a_dedicated_mac_stays_on_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, reads: bool
) -> None:
    """A task that holds a dedicated Mac keeps its children with their parent (ADR-325), also while another device runs
    the program and has room. The reviewer of the second program starts there while the runner starts a child on the
    program the answer names (`child.program`; ADR-1882, second amendment of 2026-12-29); with an older one, which
    would start the wrong program, it runs the base's model instead (reason `no_device`)."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    if reads:
        keys.execute("UPDATE hub.device SET features = array_append(features, 'child.program')")
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'mac.request',"
        " 'succeeded', %s, %s FROM hub.session WHERE id = %s",
        new_id(),
        now,
        now,
        session,
    )
    params = {"purpose": "Review 2", "prompt": "Review pull request 7.", "model_id": ASTRA, "profile": "review"}
    checked = checks.check(check_request(SUBAGENT, params))
    body = {**ops.request(session, SUBAGENT), "child_model": checked["model_id"], "child_profile": checked["profile"]}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert ops.operation(str(body["operation_id"]))[:2] == ("accepted", None)
    child = str(response.json()["child_session_id"])
    assert keys.rows("SELECT requested_model, device_id::text FROM hub.session WHERE id = %s", child) == [
        (ASTRA if reads else "claude-fable-5-2", keys.device.id)
    ]
    own = keys.rows("SELECT session_id::text, agent_program FROM hub.session_combination")
    assert own == ([(child, CODEX)] if reads else [])
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == (
        [] if reads else [("no_device",)]
    )
