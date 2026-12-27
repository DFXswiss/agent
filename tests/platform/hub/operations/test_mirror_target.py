"""U-HUB-operations (ADR-2032 S9): what a registration of a reading GitHub operation says it reads is kept with the
operation, and only the types the routes of the mirror answer name it."""

from __future__ import annotations

import pytest

from agent_hub.ghmirror import sessionchecks, sessionlist, sessionread
from agent_hub.operations.register import MIRROR_TYPES
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.operations.support import Ops

TARGET = "900f90a539cc16accd22fecb13a4f859e9aaf8be502e296433f1c8bf791105ae"
"""`octo/repo`, `number` 7: the same digest as `tests/platform/runner/github/test_rights.py` names."""


def test_the_target_is_kept_with_the_operation(ops: Ops) -> None:
    assert sessionread.target("Octo/Repo", "number", 7).hex() == TARGET
    _task, session = ops.session()
    for given in (TARGET, None):
        body = ops.request(session, "github.get_pull_request", mirror_target=given)
        assert ops.register(body).status_code == 200
        [(kept,)] = ops.desk.rows("SELECT mirror_target FROM hub.operation WHERE id = %s", body["operation_id"])
        assert (None if kept is None else bytes(kept).hex()) == given


@pytest.mark.parametrize(("op_type", "target"), [("github.push", TARGET), ("github.get_pull_request", TARGET[1:])])
def test_another_type_or_form_is_refused(ops: Ops, op_type: str, target: str) -> None:
    _task, session = ops.session()
    body = ops.request(session, op_type, mirror_target=target)
    response = ops.fleet.client(ops.device).post("/v1/device/operations", json=body, extensions=NOT_CONTRACT)
    assert response.status_code == 400
    assert response.json()["detail"] == {"pointers": ["/mirror_target"]}


def test_the_types_are_those_the_routes_answer() -> None:
    served = {
        *sessionread.PULL_TYPES,
        *sessionread.COMMENT_TYPES,
        *sessionread.REVIEW_TYPES,
        *sessionchecks.CHECK_TYPES,
        *sessionchecks.RUN_TYPES,
        *sessionlist.TYPES,
    }
    assert served == MIRROR_TYPES
