"""U-RUN-operations (ADR-1106 section 3, contracts/changes/MAC-BOOKING-REFUSED.md): the runner's side of the two
refusals `workvm_unavailable` of a `mac.request` - the hub's reason `mac_booking_refused` read from a rejection, and the
session's sentence of each reason: ask again shortly while the booking is pending, tell the person when the Mac stays on
another device. The hub's side is tested in `tests/platform/hub/macbooking/test_refusal.py`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.operations import failures, pipeline, register
from agent_runner.sync.ws import FEATURES

REQUEST = "mac.request"


def test_the_runner_announces_that_it_reads_the_reason() -> None:
    assert "mac.refusal" in FEATURES


@pytest.mark.parametrize("reason", ["pending", "elsewhere"])
def test_the_reason_of_a_refusal(reason: str) -> None:
    """`mac_booking_refused` is read from a rejection `workvm_unavailable` as `pending` or `elsewhere`."""
    decided = register.parse_decision(
        {"state": "rejected", "error_code": "workvm_unavailable", "mac_booking_refused": reason}
    )
    assert (decided.state, decided.error_code, decided.mac_refused) == ("rejected", "workvm_unavailable", reason)


def test_without_the_reason_nothing_is_named() -> None:
    plain = register.parse_decision({"state": "rejected", "error_code": "workvm_unavailable"})
    assert plain.mac_refused is None


@pytest.mark.parametrize(
    "bad",
    [
        {"state": "rejected", "error_code": "workvm_unavailable", "mac_booking_refused": "busy"},
        {"state": "rejected", "error_code": "workvm_unavailable", "mac_booking_refused": None},
        # a list or an object is no key of the table of reasons: a bad decision, never a TypeError
        {"state": "rejected", "error_code": "workvm_unavailable", "mac_booking_refused": ["pending"]},
        {"state": "rejected", "error_code": "workvm_unavailable", "mac_booking_refused": {"reason": "pending"}},
        {"state": "rejected", "error_code": "rights_denied", "mac_booking_refused": "pending"},
        {"state": "denied", "error_code": "workvm_unavailable", "mac_booking_refused": "pending"},
        {"state": "accepted", "mac_booking_refused": "pending"},
    ],
)
def test_a_reason_out_of_form_is_no_decision(bad: dict[str, Any]) -> None:
    """Another value, the reason on another refusal or on an accepted answer is no decision (the contract)."""
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision(bad)


def test_each_reason_has_its_own_sentence() -> None:
    """The session reads what to do: ask again shortly for `pending`, tell the person if it persists for `elsewhere`;
    without the reason the neutral reason of the code, as before."""
    op = SimpleNamespace(type=REQUEST, params={}, checked=None)

    def message(decision: register.Decision) -> dict[str, Any]:
        return pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)

    pending = message(register.Decision("rejected", error_code="workvm_unavailable", mac_refused="pending"))
    elsewhere = message(register.Decision("rejected", error_code="workvm_unavailable", mac_refused="elsewhere"))
    assert pending == {"code": "workvm_unavailable", "message": failures.MAC_REFUSALS["pending"]}
    assert elsewhere == {"code": "workvm_unavailable", "message": failures.MAC_REFUSALS["elsewhere"]}
    assert pending["message"] != elsewhere["message"]
    assert "Ask again in a few minutes" in pending["message"]
    assert "tell the person" not in pending["message"]
    assert "tell the person" in elsewhere["message"]
    plain = message(register.Decision("rejected", error_code="workvm_unavailable"))
    assert plain["message"] == failures.hub_reason(REQUEST, "rejected", "workvm_unavailable")
