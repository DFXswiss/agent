"""The test client's contract checks held back by `contracts_after` (`tests/platform/hub/conftest.py`, ADR-1191
section 2): outside a block they run inside the call; inside one they run, in full and in their order, when the block
ends, so a timed call carries none of them; a block left by an exception runs none."""

from __future__ import annotations

import httpx
import jsonschema
import pytest

from tests.platform.hub.conftest import HubHarness, check_contract_request, check_contract_response
from tests.platform.hub.contract_checks import contracts_after

SUMMARY = "https://hub.test/v1/me/subscriptions/summary"


def _request(**params: str) -> httpx.Request:
    return httpx.Request("GET", SUMMARY, params=params)


def _answer(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, request=_request())


def test_outside_a_block_a_request_is_checked_in_the_call() -> None:
    check_contract_request(_request(variant="general"))
    with pytest.raises(jsonschema.ValidationError):
        check_contract_request(_request(variant="other"))


def test_outside_a_block_an_answer_is_checked_in_the_call() -> None:
    with pytest.raises(jsonschema.ValidationError):
        check_contract_response(_answer(b"{}"))


def _invalid_block(ran: list[str]) -> None:
    """A block with a valid request, an invalid one and an invalid answer; `ran` notes that its body ran to its end."""
    with contracts_after():
        check_contract_request(_request(variant="general"))
        check_contract_request(_request(variant="other"))
        check_contract_response(_answer(b"{}"))
        ran.append("end of the block")  # none of the checks ran inside the block


def _failing_block() -> None:
    """A block that an exception leaves after an invalid answer."""
    with contracts_after():
        check_contract_response(_answer(b"{}"))
        raise RuntimeError("the call failed")


def test_inside_a_block_the_checks_run_when_it_ends() -> None:
    ran: list[str] = []
    with pytest.raises(jsonschema.ValidationError) as failed:
        _invalid_block(ran)
    assert ran == ["end of the block"]
    # in their order: the invalid request's check fails first, the answer's is not reached
    assert failed.value.instance == "other"


def test_a_block_with_valid_requests_only_ends_quietly() -> None:
    with contracts_after():
        check_contract_request(_request(variant="general"))
        check_contract_request(_request(step="300"))
    # outside again: the next check runs in the call
    with pytest.raises(jsonschema.ValidationError):
        check_contract_request(_request(step="0"))


def test_the_hooks_of_the_hubs_client_hold_their_checks_in_a_block(hub: HubHarness) -> None:
    # the contract hooks the fixture set, of the conftest pytest loaded (module `conftest`, not this file's import of
    # it), so found by their names; beside them the client may hold other hooks (`placed_after_the_answer`)
    hooks = hub.base.event_hooks
    [on_request] = [hook for hook in hooks["request"] if hook.__name__ == check_contract_request.__name__]
    [on_response] = [hook for hook in hooks["response"] if hook.__name__ == check_contract_response.__name__]
    ran: list[str] = []

    def block() -> None:
        with contracts_after():
            on_request(_request(variant="other"))
            on_response(_answer(b"{}"))
            ran.append("end of the block")

    with pytest.raises(jsonschema.ValidationError):
        block()
    assert ran == ["end of the block"]


def test_a_block_left_by_an_exception_runs_no_check() -> None:
    with pytest.raises(RuntimeError, match="the call failed"):
        _failing_block()
    # and the block is closed: the next check runs in the call
    with pytest.raises(jsonschema.ValidationError):
        check_contract_response(_answer(b"{}"))
