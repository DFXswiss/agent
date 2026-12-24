"""U-HUB-operations (docs/platform/pull-request-records.md, "Shapes"; DFXswiss/agent#2425): the auto-merge class a
review record confirms, through check H3f of `POST /v1/device/operations` - a registration whose `review_record` names
the class stores it in the record's column, one without it stores none, and a class outside the closed list is a
malformed registration (`400 request_invalid`); the pull request's records (`store.pull_extension`) answer the class of
each review record. Behind the switch `pull_records`, as every review record; the closed list and the database's checks
are `tests/platform/hub/records/test_automerge_class.py` and `tests/platform/hub/records/test_store.py`."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.records import store
from agent_runner.operations import review_record as runner_record
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    HEAD,
    REPO,
    TYPE,
    in_addition,
    records,
    seed,
    told,
    verdict,
)


def stored(ops: Ops) -> list[tuple[Any, ...]]:
    """The run and the class of every record, in their order."""
    return cast(list[tuple[Any, ...]], ops.desk.rows("SELECT run, automerge_class FROM hub.pull_record ORDER BY run"))


@in_addition
def test_the_record_keeps_the_class_its_review_confirms_and_the_records_answer_it(ops: Ops) -> None:
    """Review 1 confirms `feature_off`, Review 2 names no class: the first record keeps the class, the second none,
    and the pull request's records answer both; a repetition answers the same and stores nothing more."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session, automerge_class="feature_off")
    assert told(ops.register(body).json()) == ACCEPTED
    assert told(ops.register(verdict(ops, session, run=2)).json()) == ACCEPTED
    assert stored(ops) == [(1, "feature_off"), (2, None)]
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert len(records(ops)) == 2
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, org, REPO, 7, head=HEAD)["head_records"]
    answered = [(item["review"]["run"], item["review"][runner_record.CLASS]) for item in found]
    assert sorted(answered) == [(1, "feature_off"), (2, None)]


@in_addition
def test_a_null_class_is_none(ops: Ops) -> None:
    """A registration that names the class null is one without a class."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(verdict(ops, session, automerge_class=None)).json()) == ACCEPTED
    assert stored(ops) == [(1, None)]


@in_addition
@pytest.mark.parametrize("value", ["refactor", "Bugfix", "", 1, ["tests"]])
def test_a_class_outside_the_list_is_a_malformed_registration(ops: Ops, value: object) -> None:
    """The form check refuses it before any decision: `400 request_invalid`, no record and no operation."""
    task, session = ops.session()
    seed(ops, task)
    response = ops.register(verdict(ops, session, automerge_class=value), extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"
    assert records(ops) == []
