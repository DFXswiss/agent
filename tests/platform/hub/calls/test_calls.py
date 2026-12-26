"""Every line of `lines.py` gets the answer it names. `scripts/measure_response_time.py` runs one of these tests alone
to measure the endpoint of its line."""

from __future__ import annotations

import pytest

from tests.platform.hub.calls.lines import CALLS, PAGES
from tests.platform.hub.calls.stage import Stage
from tests.platform.hub.calls.states import STATES


@pytest.mark.parametrize("endpoint", CALLS)
def test_the_call_is_answered(stage: Stage, endpoint: str) -> None:
    call = CALLS[endpoint]
    if call.state:
        STATES[call.state](stage)
    method, _, path = endpoint.partition(" ")
    options = {} if call.body is None else {"json": stage.fill(call.body)}
    if call.query:
        options["params"] = stage.fill(call.query)
    client = stage.clients[call.role]
    answer = client.request(method, stage.address(path, call.path), **options)
    assert answer.status_code == call.status, answer.text
    for field, expected in call.answer.items():
        found = answer.json()
        for name in field.split("."):
            found = found[name]
        assert found if expected is ... else found == expected, (field, answer.text)


def test_the_pages_are_answered(stage: Stage) -> None:
    for endpoint in PAGES:
        answer = stage.hub.anon.get(stage.address(endpoint.removeprefix("GET "), {}, default="1"))
        assert (answer.status_code, answer.headers["content-type"]) == (200, "text/html; charset=utf-8"), endpoint


def test_every_state_is_used() -> None:
    assert {call.state for call in CALLS.values()} - {""} == set(STATES)
