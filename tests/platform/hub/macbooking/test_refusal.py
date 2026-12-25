"""U-HUB-macbooking: the two refusals `workvm_unavailable` of a `mac.request` (ADR-1106 section 3,
contracts/changes/MAC-BOOKING-REFUSED.md) - the answer names which one it is (`mac_booking_refused`: `pending` while
the workgroup's booking waits for the request that created it, `elsewhere` while the booked Mac is in another device's
stock), only to a device whose runner announced `mac.refusal`, and never on a repetition (Review 2 of #1106, finding
12). The runner's side is tested in `tests/platform/runner/operations/test_mac_refusal.py`."""

from __future__ import annotations

from agent_hub.device.features import MAC_REFUSAL
from agent_hub.macbooking import registration
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.events.support import Json
from tests.platform.hub.macbooking.test_booking import announce, ask, scene
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor


def knows_reasons(bill: Bill, device: Actor | None = None) -> None:
    bill.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s",
        MAC_REFUSAL,
        (device or bill.device).id,
    )


def refused(ops: Ops, session: str, device: Actor | None = None) -> tuple[Json, Json]:
    """The answer of a refused `mac.request` and the answer of its repetition."""
    body = ops.request(session, "mac.request", **({} if device is None else {"device": device}))
    body["mac_booking"] = {}
    first = ops.register(body) if device is None else ops.register(body, device)
    again = ops.register(body) if device is None else ops.register(body, device)
    assert (first.status_code, again.status_code) == (200, 200), first.text
    return dict(first.json()), dict(again.json())


def test_a_pending_booking_is_named_pending(bill: Bill, ops: Ops) -> None:
    scene(bill)
    knows_reasons(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    ask(ops, first)
    answer, repeated = refused(ops, second)
    assert answer == {"state": "rejected", "error_code": registration.PENDING, "mac_booking_refused": "pending"}
    # a repetition answers the code alone, as before
    assert repeated["error_code"] == registration.PENDING
    assert "mac_booking_refused" not in repeated


def test_a_mac_on_another_device_is_named_elsewhere(bill: Bill, ops: Ops) -> None:
    scene(bill)
    other = bill.scene.other_device
    announce(bill, other)
    knows_reasons(bill, other)
    _task, first = bill.meter.session()
    _task_b, elsewhere = bill.meter.session(device=other)
    ask(ops, first)
    answer, _repeated = refused(ops, elsewhere, other)
    assert answer == {"state": "rejected", "error_code": registration.ELSEWHERE, "mac_booking_refused": "elsewhere"}


def test_an_older_runner_reads_the_code_alone(bill: Bill, ops: Ops) -> None:
    scene(bill)
    _task, first = bill.meter.session()
    _task_b, second = bill.meter.session()
    ask(ops, first)
    answer, _repeated = refused(ops, second)
    assert answer == {"state": "rejected", "error_code": registration.PENDING}


def test_the_field_only_for_the_decision_written() -> None:
    """The reason is named only while the decision written is still that refusal (a later step may change it)."""
    rejected = ("rejected", "workvm_unavailable")
    assert registration.refused_field("pending", rejected, announced=True) == {"mac_booking_refused": "pending"}
    assert registration.refused_field("elsewhere", rejected, announced=True) == {"mac_booking_refused": "elsewhere"}
    assert registration.refused_field("pending", rejected, announced=False) == {}
    assert registration.refused_field(None, rejected, announced=True) == {}
    assert registration.refused_field("pending", ("rejected", "params_lost"), announced=True) == {}
    assert registration.refused_field("pending", ("accepted", None), announced=True) == {}
    assert registration.CODES == {"pending": registration.PENDING, "elsewhere": registration.ELSEWHERE}
