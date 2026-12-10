"""U-RUN-guestlink client: `orchestrator_telegram` (`POST /v1/sessions/{id}/orchestrator/telegram`), the call the
runner's Telegram bridge makes for a text of the user: the request it sends, the answer it returns, its read limit
and its failures (nothing sent, or an unknown outcome)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from agent_guest import orchestrator
from agent_runner.guestlink import client as client_module
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnreachable

from .conftest import Guest
from .test_client import SESSION, mock

EVENT = "0193000a-0000-7000-8000-00000000000d"
ANSWER = {"event_id": EVENT, "scope_seq": 3, "session_id": SESSION}
TEXT = "Please look at the failing build."
PROMPT_ID = "0193000a-0000-7000-8000-0000000000a1"
"""The event ID the runner derived from the Telegram update."""


def call(handler: Any) -> Any:
    async def body() -> Any:
        async with mock(handler) as client:
            return await client.orchestrator_telegram(SESSION, TEXT, PROMPT_ID)

    return asyncio.run(body())


def test_the_text_goes_in_the_body_and_the_answer_names_the_prompt() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANSWER)

    assert call(handler) == ANSWER
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", f"/v1/sessions/{SESSION}/orchestrator/telegram")
    assert json.loads(request.content) == {"text": TEXT, "prompt_id": PROMPT_ID}
    assert TEXT not in str(request.url)
    assert request.extensions["timeout"]["read"] == client_module.TELEGRAM_TIMEOUT_S
    # the guest runs the tool for up to its own limit; the runner waits a little longer
    assert client_module.TELEGRAM_TIMEOUT_S > orchestrator.TOOL_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {**ANSWER, "event_id": 1},
        {**ANSWER, "scope_seq": "3"},
        {**ANSWER, "scope_seq": True},
        {**ANSWER, "session_id": None},
    ],
)
def test_an_answer_of_another_shape_is_a_protocol_error(answer: dict[str, Any]) -> None:
    with pytest.raises(GuestProtocolError):
        call(lambda request: httpx.Response(200, json=answer))


@pytest.mark.parametrize(
    ("status", "error", "cause"),
    [
        (404, "not_found", None),
        (409, "state_conflict", "not_orchestrator"),
        (400, "request_invalid", "invalid_argument"),
        (409, "id_conflict", "prompt_taken"),
        (503, "unavailable", "hub_unreachable"),
    ],
)
def test_a_refusal_names_the_guests_code_and_the_tools_cause(status: int, error: str, cause: str | None) -> None:
    detail = {} if cause is None else {"detail": {"cause": cause}}
    with pytest.raises(GuestRefused) as refused:
        call(lambda request: httpx.Response(status, json={"error": error, **detail}))
    assert (refused.value.status, refused.value.error, refused.value.cause) == (status, error, cause)
    assert TEXT not in str(refused.value)


def test_a_timeout_is_an_unknown_outcome() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(GuestUnreachable):
        call(handler)


def test_a_session_id_that_is_no_path_segment_is_refused_before_sending() -> None:
    async def body() -> None:
        async with mock(lambda request: httpx.Response(200, json=ANSWER)) as client:
            await client.orchestrator_telegram("../x", TEXT, PROMPT_ID)

    with pytest.raises(GuestProtocolError):
        asyncio.run(body())


def test_the_real_guest_refuses_a_session_that_is_no_orchestrator(guest: Guest) -> None:
    async def body() -> GuestRefused:
        async with GuestClient(guest.socket, guest.token) as client:
            with pytest.raises(GuestRefused) as refused:
                await client.orchestrator_telegram(SESSION, TEXT, PROMPT_ID)
            return refused.value

    refused = asyncio.run(body())
    # the body with the prompt's ID passes the guest's contract: the refusal is the session's, not the request's
    assert (refused.status, refused.error) == (404, "not_found")
