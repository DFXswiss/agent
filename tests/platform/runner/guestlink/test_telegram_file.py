"""U-RUN-guestlink client: `orchestrator_telegram_file` (`POST /v1/sessions/{id}/orchestrator/telegram/file`, ADR-908),
the call the runner's Telegram bridge makes for a picture or a file of the user: the request it sends, the answer it
returns, its read limit and its failures."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx
import pytest

from agent_guest import orchestrator
from agent_runner.guestlink import client as client_module
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnreachable

from .conftest import Guest
from .test_client import SESSION, mock
from .test_telegram import ANSWER, PROMPT_ID

DATA = b"\x89PNG\r\n\x1a\n\xff\xfe fake png"
DESCRIBED = {"name": "screenshot.png", "type": "image/png", "caption": "mach dafür einen task", "album": None}


def call(handler: Any) -> Any:
    async def body() -> Any:
        async with mock(handler) as client:
            return await client.orchestrator_telegram_file(SESSION, DATA, DESCRIBED, PROMPT_ID)

    return asyncio.run(body())


def test_the_file_goes_as_base64url_in_the_body_with_its_description() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANSWER)

    assert call(handler) == ANSWER
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", f"/v1/sessions/{SESSION}/orchestrator/telegram/file")
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    assert {key: body[key] for key in DESCRIBED} == DESCRIBED
    assert body["prompt_id"] == PROMPT_ID
    assert base64.urlsafe_b64decode(body["data"] + "=" * (-len(body["data"]) % 4)) == DATA
    assert "mach" not in str(request.url)
    # the guest runs the tool for up to its own bound of a file (the upload in chunks through the relay): the runner
    # waits for it and the margin of the answer
    assert request.extensions["timeout"]["read"] == client_module.FILE_TIMEOUT_S
    assert client_module.FILE_TOOL_TIMEOUT_S == orchestrator.FILE_TOOL_TIMEOUT_SECONDS
    assert client_module.FILE_TIMEOUT_S == orchestrator.FILE_TOOL_TIMEOUT_SECONDS + client_module.TELEGRAM_MARGIN_S


def test_the_body_is_built_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[bool] = []
    real = client_module.file_body

    def watched(data: bytes, described: Mapping[str, Any], prompt_id: str) -> bytes:
        threads.append(threading.current_thread() is threading.main_thread())
        return real(data, described, prompt_id)

    monkeypatch.setattr(client_module, "file_body", watched)
    assert call(lambda request: httpx.Response(200, json=ANSWER)) == ANSWER
    assert threads == [False]


@pytest.mark.parametrize("size", range(1, 7))
def test_the_body_is_the_json_of_the_file_without_padding(size: int) -> None:
    """For every length of the padding the body reads as the JSON of the file's base64url without padding and its
    description; a caption beyond ASCII and an album are carried as they are."""
    data = bytes(range(250, 250 - size, -1))
    described = {**DESCRIBED, "caption": 'é "quoted"', "album": "13579"}
    expected = {"data": base64.urlsafe_b64encode(data).decode("ascii").rstrip("="), **described, "prompt_id": PROMPT_ID}
    assert json.loads(client_module.file_body(data, described, PROMPT_ID)) == expected


def test_a_hand_over_past_its_total_bound_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "FILE_TIMEOUT_S", 0.05)

    async def stalled() -> AsyncIterator[bytes]:
        yield b'{"event_id": '
        await asyncio.Event().wait()  # never set
        yield b"}"

    with pytest.raises(GuestUnreachable) as caught:
        call(lambda request: httpx.Response(200, content=stalled()))
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_an_answer_of_another_shape_is_a_protocol_error() -> None:
    with pytest.raises(GuestProtocolError):
        call(lambda request: httpx.Response(200, json={**ANSWER, "scope_seq": "3"}))


def test_a_file_the_tool_refuses_is_request_invalid() -> None:
    with pytest.raises(GuestRefused) as refused:
        call(lambda request: httpx.Response(400, json={"error": "request_invalid", "detail": {"cause": "x"}}))
    assert (refused.value.error, refused.value.cause) == ("request_invalid", "x")


def test_the_real_guest_takes_the_body_and_refuses_a_session_that_is_no_orchestrator(guest: Guest) -> None:
    async def body() -> GuestRefused:
        async with GuestClient(guest.socket, guest.token) as client:
            with pytest.raises(GuestRefused) as refused:
                await client.orchestrator_telegram_file(SESSION, DATA, DESCRIBED, PROMPT_ID)
            return refused.value

    refused = asyncio.run(body())
    # the body passes the guest's contract: the refusal is the session's, not the request's
    assert (refused.status, refused.error) == (404, "not_found")
