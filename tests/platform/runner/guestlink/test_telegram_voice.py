"""U-RUN-guestlink client: `orchestrator_telegram_voice` (`POST /v1/sessions/{id}/orchestrator/telegram/voice`,
ADR-835), the call the runner's Telegram bridge makes for a voice message of the user: the request it sends, the answer
it returns, its read limit and its failures."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from agent_guest import orchestrator, transcribe
from agent_runner.guestlink import client as client_module
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import GuestProtocolError, GuestRefused, GuestUnreachable

from .conftest import Guest
from .test_client import SESSION, mock
from .test_telegram import ANSWER, PROMPT_ID

AUDIO = b"OggS\x00\xff\xfe fake opus"


def call(handler: Any) -> Any:
    async def body() -> Any:
        async with mock(handler) as client:
            return await client.orchestrator_telegram_voice(SESSION, AUDIO, PROMPT_ID)

    return asyncio.run(body())


def test_the_audio_goes_as_base64url_in_the_body_and_the_answer_names_the_prompt() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANSWER)

    assert call(handler) == ANSWER
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", f"/v1/sessions/{SESSION}/orchestrator/telegram/voice")
    assert request.headers["content-type"] == "application/json"
    body = json.loads(request.content)
    assert set(body) == {"audio", "prompt_id"}
    assert body["prompt_id"] == PROMPT_ID
    assert "=" not in body["audio"]
    assert base64.urlsafe_b64decode(body["audio"] + "=" * (-len(body["audio"]) % 4)) == AUDIO
    # the guest transcribes for up to its own bound - its stops of the leftover units and of its own unit included, as
    # the unit's call gets only the time left of it (`agent_guest.transcribe.LinuxTranscriber.transcribe`) -, then runs
    # the tool (not after a wait that ran out, which is `transcriber_unavailable`): the runner waits for both
    assert request.extensions["timeout"]["read"] == client_module.VOICE_TIMEOUT_S
    transcription = transcribe.TIMEOUT_SECONDS + transcribe.GRACE_SECONDS  # the stops and the unit's call, together
    worst = transcription + orchestrator.TOOL_TIMEOUT_SECONDS
    assert worst < client_module.VOICE_TIMEOUT_S


def test_the_body_is_built_in_a_worker_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Up to 20 MiB of audio as b64u in JSON: never encoded on the event loop."""
    threads: list[bool] = []
    real = client_module.voice_body

    def watched(audio: bytes, prompt_id: str) -> bytes:
        threads.append(threading.current_thread() is threading.main_thread())
        return real(audio, prompt_id)

    monkeypatch.setattr(client_module, "voice_body", watched)
    assert call(lambda request: httpx.Response(200, json=ANSWER)) == ANSWER
    assert threads == [False]
    assert json.loads(real(b"\xff", PROMPT_ID)) == {"audio": "_w", "prompt_id": PROMPT_ID}


@pytest.mark.parametrize("size", range(7))
def test_the_body_is_the_compact_json_of_the_audio_without_padding(size: int) -> None:
    """The body built with one copy of the encoding is byte for byte what `json.dumps` with compact separators writes,
    for every length of the padding (none, one, two signs)."""
    audio = bytes(range(250, 250 - size, -1))
    expected = {"audio": base64.urlsafe_b64encode(audio).decode("ascii").rstrip("="), "prompt_id": PROMPT_ID}
    assert client_module.voice_body(audio, PROMPT_ID) == json.dumps(expected, separators=(",", ":")).encode("ascii")
    assert client_module.voice_body(audio, 'a"bé') == json.dumps(
        {**expected, "prompt_id": 'a"bé'}, separators=(",", ":")
    ).encode("ascii")


def test_a_hand_over_past_its_total_bound_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hand-over is bounded as a whole by `VOICE_TIMEOUT_S` (patched small), not only per read: an answer whose
    second chunk never comes is `GuestUnreachable` (an outcome nobody can tell), without a chained exception."""
    monkeypatch.setattr(client_module, "VOICE_TIMEOUT_S", 0.05)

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


@pytest.mark.parametrize("cause", ["untranscribable", "voice_too_long"])
def test_no_transcript_is_request_invalid_with_its_cause(cause: str) -> None:
    with pytest.raises(GuestRefused) as refused:
        call(lambda request: httpx.Response(400, json={"error": "request_invalid", "detail": {"cause": cause}}))
    assert (refused.value.error, refused.value.cause) == ("request_invalid", cause)


def test_the_real_guest_takes_the_body_and_refuses_a_session_that_is_no_orchestrator(guest: Guest) -> None:
    async def body() -> GuestRefused:
        async with GuestClient(guest.socket, guest.token) as client:
            with pytest.raises(GuestRefused) as refused:
                await client.orchestrator_telegram_voice(SESSION, AUDIO, PROMPT_ID)
            return refused.value

    refused = asyncio.run(body())
    # the body passes the guest's contract: the refusal is the session's, not the request's
    assert (refused.status, refused.error) == (404, "not_found")
