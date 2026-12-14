"""U-HUB-operations (ADR-631, addendum of 2026-12-12): the hub hands no `test.run` to another device and takes no copy
of a workspace. A registration that names `workspace_copy` (a runner before the addendum) is refused like any unknown
field, nothing is stored; the answer of an accepted `test.run` never names `handed_to`; the routes of the CI handover
are gone."""

from __future__ import annotations

import pytest

from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import new_id


def test_a_registration_with_a_workspace_copy_is_refused_and_nothing_is_stored(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "test.run")
    body["workspace_copy"] = {"object_id": new_id(), "memory_mib": 8192}
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.context_object") == [(0,)]


def test_an_accepted_test_run_runs_on_the_session_s_device(ops: Ops) -> None:
    _task, session = ops.session()
    operation, answer = ops.decide(session, "test.run")
    assert answer == {"state": "accepted"}
    assert ops.desk.rows("SELECT handed_to, handed_object FROM hub.operation WHERE id = %s", operation) == [
        (None, None)
    ]


# fixed IDs: the parameters must be the same in every xdist worker (a fresh ID per collection splits the collection)
HANDOVER_ID = "0193000a-0000-7000-8000-00000000c1a0"


@pytest.mark.parametrize("path", ["", "/room", f"/{HANDOVER_ID}/report", f"/{HANDOVER_ID}/cancel"])
def test_the_routes_of_the_ci_handover_are_gone(ops: Ops, path: str) -> None:
    client = ops.fleet.client(ops.device)
    response = client.post(f"/v1/device/ci-handovers{path}", json={}, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
