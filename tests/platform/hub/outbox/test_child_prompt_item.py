"""U-HUB-outbox (ADR-631 contracts): the item `child_prompt` of a child whose parent runs on another device.

The base handler checks the device time (`agent_hub.outbox.handlers_child_prompt`); the operations area routes and
answers the instruction after it (`agent_hub.operations.remote`, step 4; its cases are
`tests/platform/hub/operations/test_remote_children.py`). An item that names no instruction is refused and changes
nothing.
"""

from __future__ import annotations

import pytest

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item


def _prompt(outbox: Outbox, origin_seq: int, session: str, step: str) -> dict[str, object]:
    body = {"operation_id": new_id(), "session_id": session, "step": step, "at": outbox.now(-0.04)}
    return item(origin_seq, "child_prompt", body)


@pytest.mark.parametrize("step", ["routed", "accepted"])
def test_an_item_without_its_instruction_is_refused_and_changes_nothing(outbox: Outbox, step: str) -> None:
    _task, session = outbox.session()
    before = outbox.desk.session(session)
    assert outbox.statuses(_prompt(outbox, 1, session, step)) == [(1, "rejected", "not_found")]
    assert outbox.desk.session(session) == before
    assert outbox.receipts() == [(1, "child_prompt", "rejected", "not_found")]


def test_an_item_that_breaks_the_contract_or_its_time_is_refused(outbox: Outbox) -> None:
    _task, session = outbox.session()
    unknown = _prompt(outbox, 1, session, "started")
    extra = _prompt(outbox, 2, session, "routed")
    extra["body"]["jobs"] = True  # type: ignore[index]
    bad_time = _prompt(outbox, 3, session, "accepted")
    bad_time["body"]["at"] = "2026-02-31T10:00:00.000Z"  # type: ignore[index]
    response = outbox.push(unknown, extra, extensions=NOT_CONTRACT)
    assert [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]] == [
        (1, "rejected", "request_invalid"),
        (2, "rejected", "request_invalid"),
    ]
    assert outbox.statuses(bad_time) == [(3, "rejected", "request_invalid")]
    assert [row["item_kind"] for row in outbox.rejected_audit()] == ["child_prompt"] * 3
