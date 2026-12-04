"""U-HUB-outbox (ADR-631 contracts): the item `session_release` and the reason `device_short` of a released session.

The hub of this release lists no release request, so it settles nothing yet (`agent_hub.outbox.handlers_release`): it
takes the answer only from the device the session runs on and keeps the session as it is. `device_short` is the reason
of the transitions `stopping` and `stopped` of a released session; like `device_failed` it is listed with the session
failure reasons, so the session row can carry it.
"""

from __future__ import annotations

import pytest

from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item


def _release(outbox: Outbox, origin_seq: int, session: str, outcome: str) -> dict[str, object]:
    body: dict[str, object] = {"session_id": session, "outcome": outcome, "at": outbox.now(-0.04)}
    if outcome == "cutting":
        body["prompt_event_id"] = new_id()  # `cutting` names the cut prompt (implementation step 2)
    return item(origin_seq, "session_release", body)


@pytest.mark.parametrize("outcome", ["releasing", "cutting", "busy"])
def test_an_answer_of_the_session_device_is_taken_and_changes_nothing(outbox: Outbox, outcome: str) -> None:
    _task, session = outbox.session()
    before = outbox.desk.session(session)
    assert outbox.statuses(_release(outbox, 1, session, outcome)) == [(1, "ok", None)]
    assert outbox.desk.session(session) == before
    assert outbox.receipts() == [(1, "session_release", "ok", None)]


def test_an_answer_is_taken_only_from_the_device_of_the_session(outbox: Outbox) -> None:
    _task, foreign = outbox.session(outbox.scene.other_device)
    _task2, unplaced = outbox.scene.start_session(placed=False)
    assert outbox.statuses(
        _release(outbox, 1, foreign, "busy"),
        _release(outbox, 2, new_id(), "busy"),
        _release(outbox, 3, unplaced, "releasing"),
    ) == [(1, "rejected", "forbidden"), (2, "rejected", "not_found"), (3, "rejected", "forbidden")]
    assert [row["item_kind"] for row in outbox.rejected_audit()] == ["session_release"] * 3


def test_an_answer_that_breaks_the_contract_is_refused(outbox: Outbox) -> None:
    _task, session = outbox.session()
    unknown = _release(outbox, 1, session, "moved")
    extra = _release(outbox, 2, session, "busy")
    extra["body"]["cut"] = True  # type: ignore[index]
    bad_time = _release(outbox, 3, session, "busy")
    bad_time["body"]["at"] = "2026-02-31T10:00:00.000Z"  # type: ignore[index]
    response = outbox.push(unknown, extra, extensions=NOT_CONTRACT)
    assert [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]] == [
        (1, "rejected", "request_invalid"),
        (2, "rejected", "request_invalid"),
    ]
    assert outbox.statuses(bad_time) == [(3, "rejected", "request_invalid")]


def test_device_short_ends_a_released_session(outbox: Outbox) -> None:
    """The session row and frame carry the reason as a session failure reason, like `device_failed` (the test client
    validates the session row against the contract)."""
    _task, session = outbox.session()
    assert outbox.statuses(
        outbox.transition(1, session, "stopping", "device_short"),
        outbox.transition(2, session, "stopped", "device_short"),
    ) == [(1, "ok", None), (2, "ok", None)]
    row = outbox.desk.session(session)
    assert (row["state"], row["state_reason"]) == ("stopped", "device_short")


def test_the_cut_fields_are_taken_only_as_the_contract_says(outbox: Outbox) -> None:
    """`cutting` without its prompt, a prompt with `busy`, and `cut` on another transition than the `stopping` and
    the `stopped` of `device_short` are refused; the `stopping` and the end of a cut session with `cut` and
    `prompt_event_id` are taken (their use is the hub's step 3)."""
    _task, session = outbox.session()
    cutting = _release(outbox, 1, session, "cutting")
    del cutting["body"]["prompt_event_id"]  # type: ignore[attr-defined]
    busy = _release(outbox, 2, session, "busy")
    busy["body"]["prompt_event_id"] = new_id()  # type: ignore[index]
    early = outbox.transition(3, session, "working", "device_short")
    early["body"].update({"cut": True, "prompt_event_id": new_id()})
    response = outbox.push(cutting, busy, early, extensions=NOT_CONTRACT)
    assert [(r["origin_seq"], r["status"], r.get("error")) for r in response.json()["results"]] == [
        (1, "rejected", "request_invalid"),
        (2, "rejected", "request_invalid"),
        (3, "rejected", "request_invalid"),
    ]
    end = outbox.transition(5, session, "stopped", "device_short")
    end["body"].update({"cut": True, "prompt_event_id": new_id()})
    stopping = outbox.transition(
        4, session, "stopping", "device_short", cut=True, prompt_event_id=end["body"]["prompt_event_id"]
    )
    assert outbox.statuses(stopping, end) == [
        (4, "ok", None),
        (5, "ok", None),
    ]
