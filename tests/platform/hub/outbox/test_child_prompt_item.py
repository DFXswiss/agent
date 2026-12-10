"""U-HUB-outbox (ADR-631 contracts): the item `child_prompt` of a child whose parent runs on another device.

The base handler (`agent_hub.outbox.handlers_child_prompt`) checks the device time, the operation (for every step) and
the pushing device - for `routed` the device of the operation's session, for `accepted` and `refused` the device of the
child; the operations area routes and answers after it (`agent_hub.operations.remote`, ADR-631 step 4, whose cases are
`tests/platform/hub/operations/test_remote_children.py`). Here the "child" is a session of another task on the other
device, no child of the parent: step 4 refuses each item, and nothing changes.
"""

from __future__ import annotations

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item


def _instruct(outbox: Outbox, session: str) -> str:
    """An accepted `subagent.instruct` of the session (the registration's columns)."""
    operation_id = new_id()
    now = outbox.hub.clock()
    outbox.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, decided_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'subagent.instruct',"
        " 'accepted', %s, %s FROM hub.session WHERE id = %s",
        operation_id,
        now,
        now,
        session,
    )
    return operation_id


def _prompt(outbox: Outbox, origin_seq: int, operation_id: str, session: str, step: str) -> dict[str, object]:
    body = {"operation_id": operation_id, "session_id": session, "step": step, "at": outbox.now(-0.04)}
    return item(origin_seq, "child_prompt", body)


def _parent_and_child(outbox: Outbox) -> tuple[str, str, str]:
    """A parent on the scene's device with a `subagent.instruct`, and a child on the other device."""
    _task, parent = outbox.session()
    _task2, child = outbox.session(outbox.scene.other_device)
    return parent, _instruct(outbox, parent), child


def test_a_routed_instruction_for_a_session_no_child_of_the_writer_is_refused(outbox: Outbox) -> None:
    _parent, instruct, child = _parent_and_child(outbox)
    before = outbox.desk.session(child)
    assert outbox.statuses(_prompt(outbox, 1, instruct, child, "routed")) == [(1, "rejected", "forbidden")]
    assert outbox.desk.session(child) == before
    assert outbox.receipts() == [(1, "child_prompt", "rejected", "forbidden")]


def test_an_acceptance_of_an_instruction_never_routed_to_the_child_is_refused(outbox: Outbox) -> None:
    _parent, instruct, child = _parent_and_child(outbox)
    other = outbox.scene.other_device
    before = outbox.desk.session(child)
    assert outbox.statuses(_prompt(outbox, 1, instruct, child, "accepted"), device=other) == [
        (1, "rejected", "not_found")
    ]
    assert outbox.desk.session(child) == before
    assert outbox.receipts(other) == [(1, "child_prompt", "rejected", "not_found")]


def test_a_refusal_comes_only_from_the_device_of_the_child_with_its_code(outbox: Outbox) -> None:
    _parent, instruct, child = _parent_and_child(outbox)
    other = outbox.scene.other_device
    refused = _prompt(outbox, 1, instruct, child, "refused")
    refused["body"]["code"] = "not_found"  # type: ignore[index]
    wrong = _prompt(outbox, 1, instruct, child, "refused")
    wrong["body"]["code"] = "not_found"  # type: ignore[index]
    assert outbox.statuses(refused, device=other) == [(1, "rejected", "not_found")]  # never routed to it
    assert outbox.statuses(wrong) == [(1, "rejected", "forbidden")]
    no_code = _prompt(outbox, 2, instruct, child, "refused")
    response = outbox.push(no_code, device=other, extensions=NOT_CONTRACT)
    assert [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]] == [
        (2, "rejected", "request_invalid")
    ]


def test_an_item_is_taken_only_from_the_device_its_step_names(outbox: Outbox) -> None:
    _parent, instruct, child = _parent_and_child(outbox)
    other = outbox.scene.other_device
    assert outbox.statuses(
        _prompt(outbox, 1, instruct, child, "routed"),
        _prompt(outbox, 2, new_id(), child, "routed"),
        _prompt(outbox, 3, instruct, new_id(), "routed"),
        device=other,
    ) == [(1, "rejected", "forbidden"), (2, "rejected", "not_found"), (3, "rejected", "forbidden")]
    assert outbox.statuses(
        _prompt(outbox, 1, instruct, child, "accepted"),
        _prompt(outbox, 2, instruct, new_id(), "accepted"),
        _prompt(outbox, 3, instruct, new_id(), "routed"),
    ) == [(1, "rejected", "forbidden"), (2, "rejected", "not_found"), (3, "rejected", "not_found")]
    assert [row["item_kind"] for row in outbox.rejected_audit()] == ["child_prompt"] * 6


def test_an_answer_of_the_child_for_an_unknown_operation_is_not_found(outbox: Outbox) -> None:
    _parent, _instruct_id, child = _parent_and_child(outbox)
    other = outbox.scene.other_device
    refused = _prompt(outbox, 2, new_id(), child, "refused")
    refused["body"]["code"] = "not_found"  # type: ignore[index]
    assert outbox.statuses(_prompt(outbox, 1, new_id(), child, "accepted"), refused, device=other) == [
        (1, "rejected", "not_found"),
        (2, "rejected", "not_found"),
    ]
    assert [row["item_kind"] for row in outbox.rejected_audit()] == ["child_prompt"] * 2


def test_an_item_that_breaks_the_contract_or_its_time_is_refused(outbox: Outbox) -> None:
    _parent, instruct, child = _parent_and_child(outbox)
    unknown = _prompt(outbox, 1, instruct, child, "started")
    extra = _prompt(outbox, 2, instruct, child, "routed")
    extra["body"]["jobs"] = True  # type: ignore[index]
    bad_time = _prompt(outbox, 3, instruct, child, "routed")
    bad_time["body"]["at"] = "2026-02-31T10:00:00.000Z"  # type: ignore[index]
    response = outbox.push(unknown, extra, extensions=NOT_CONTRACT)
    assert [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]] == [
        (1, "rejected", "request_invalid"),
        (2, "rejected", "request_invalid"),
    ]
    assert outbox.statuses(bad_time) == [(3, "rejected", "request_invalid")]
