"""U-RUN-telegram: `getFile` and the bounded download of the runner's Telegram client (ADR-835 section 4) against
`httpx.MockTransport` - the path and size of a file, the download with its cap, the error kinds, the bot's pause and the
token canary in exceptions and logs."""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import AsyncIterator

import httpx
import pytest

from agent_runner.guestlink.client import VOICE_TIMEOUT_S
from agent_runner.telegram import client as client_module
from agent_runner.telegram.client import (
    API_URL,
    DOWNLOAD_MAX_S,
    DOWNLOAD_TIMEOUT_S,
    FILE_ID_MAX_CHARS,
    FILE_MAX_BYTES,
    File,
    FileTooLarge,
    FileUnavailable,
    Pause,
    TelegramClient,
    TelegramError,
    TelegramOptions,
)

from .test_client import TOKEN, Telegram, assert_clean, call, failure, logs, ok, refused

__all__ = ["logs"]  # the autouse fixture of test_client: no captured line holds the token or the URL

PATH = "voice/file_7.oga"


def test_get_file_posts_the_file_id_and_returns_path_and_size() -> None:
    telegram = Telegram(ok({"file_id": "f1", "file_unique_id": "u1", "file_size": 2048, "file_path": PATH}))
    assert call(telegram, lambda client: client.get_file("f1")) == File(path=PATH, size=2048)
    (request,) = telegram.requests
    assert (request.method, request.url.path) == ("POST", f"/bot{TOKEN}/getFile")
    assert telegram.body() == {"file_id": "f1"}


@pytest.mark.parametrize("size", [None, -1, "2048", True])
def test_get_file_without_a_usable_size_names_none(size: object) -> None:
    result: dict[str, object] = {"file_id": "f1", "file_path": PATH}
    if size is not None:
        result["file_size"] = size
    assert call(Telegram(ok(result)), lambda client: client.get_file("f1")) == File(path=PATH, size=None)


@pytest.mark.parametrize(
    "result",
    [
        [],
        {"file_id": "f1"},
        {"file_path": 7},
        {"file_path": "../bot/secret"},
        {"file_path": "/etc/passwd"},
        {"file_path": ".hidden/file"},
        {"file_path": "a/b/c/d/e"},
        {"file_path": "voice/file 7.oga"},
        {"file_path": ""},
    ],
)
def test_get_file_with_a_result_of_the_wrong_form_is_invalid(result: object) -> None:
    """No usable `file_path`: `FileUnavailable`, of the kind `invalid` for every caller that does not tell it apart."""
    error = failure(Telegram(ok(result)), lambda client: client.get_file("f1"))
    assert isinstance(error, FileUnavailable)
    assert (error.kind, error.description) == ("invalid", "file_unavailable")


def ok_false(code: int | None, description: str) -> httpx.Response:
    """A `200` whose body says `ok: false`, with the `error_code` `code` (none when None)."""
    body: dict[str, object] = {"ok": False, "description": description}
    if code is not None:
        body["error_code"] = code
    return httpx.Response(200, json=body)


@pytest.mark.parametrize("file_id", ["", "x" * (FILE_ID_MAX_CHARS + 1)])
def test_get_file_refuses_a_file_id_out_of_range_before_any_request(file_id: str) -> None:
    telegram = Telegram()
    with pytest.raises(ValueError, match="file ID"):
        call(telegram, lambda client: client.get_file(file_id))
    assert telegram.requests == []


def test_get_file_refused_by_telegram_keeps_its_kind_and_description() -> None:
    telegram = Telegram(refused(400, description="Bad Request: file is too big"))
    error = failure(telegram, lambda client: client.get_file("f1"))
    assert (error.kind, error.description) == ("bad_request", "Bad Request: file is too big")


def test_download_gets_the_file_below_the_bots_file_path() -> None:
    telegram = Telegram(httpx.Response(200, content=b"OggS-audio"))
    assert call(telegram, lambda client: client.download(PATH)) == b"OggS-audio"
    (request,) = telegram.requests
    assert (request.method, request.url.host) == ("GET", "api.telegram.org")
    assert request.url.path == f"/file/bot{TOKEN}/{PATH}"
    assert str(request.url).startswith(API_URL)
    assert request.extensions["timeout"]["read"] == DOWNLOAD_TIMEOUT_S
    assert request.headers["Accept-Encoding"] == "identity"  # the bytes as stored: the cap counts what arrives


async def chunks(*parts: bytes, pause: float = 0.0) -> AsyncIterator[bytes]:
    """A body that arrives in `parts`, `pause` seconds apart."""
    for part in parts:
        if pause:
            await asyncio.sleep(pause)
        yield part


def test_the_cap_counts_a_body_that_arrives_in_several_chunks() -> None:
    """The cap holds across chunks: exactly the limit in three chunks is the file, one byte more in the last chunk is
    `FileTooLarge`, and a body over the cap is not read past the chunk that crossed it."""
    exact = Telegram(httpx.Response(200, content=chunks(b"abc", b"def", b"gh")))
    assert call(exact, lambda client: client.download(PATH, 8)) == b"abcdefgh"
    over = Telegram(httpx.Response(200, content=chunks(b"abc", b"def", b"ghi")))
    assert isinstance(failure(over, lambda client: client.download(PATH, 8)), FileTooLarge)
    read: list[bytes] = []

    async def counted() -> AsyncIterator[bytes]:
        for part in (b"a" * 5, b"b" * 5, b"c" * 5):
            read.append(part)
            yield part

    assert isinstance(
        failure(Telegram(httpx.Response(200, content=counted())), lambda c: c.download(PATH, 8)), FileTooLarge
    )
    assert len(read) == 2


def test_the_prefix_of_an_answer_over_its_cap_is_joined_from_its_first_chunks_only() -> None:
    """`_TooLarge` keeps the first `PREFIX_BYTES` of the body: only the chunks that hold them are taken and joined (a
    download over its cap of 20 MiB is never copied whole for them); a body of one large chunk, or of chunks shorter
    than the prefix, gives the same prefix."""
    prefix = client_module.PREFIX_BYTES
    half = prefix // 2 + 1
    taken: list[int] = []

    class Chunk(bytes):
        def __len__(self) -> int:
            taken.append(self[0])
            return super().__len__()

    chunks: list[bytes] = [Chunk(bytes([n]) * half) for n in range(1, 200)]
    assert client_module._prefix(chunks) == bytes([1]) * half + bytes([2]) * (prefix - half)
    assert taken == [1, 2]  # the first two chunks hold the prefix: the others are never taken
    assert client_module._prefix([b"x" * (3 * prefix)]) == b"x" * prefix
    assert client_module._prefix([b"ab", b"c"]) == b"abc"


@pytest.mark.parametrize(("length", "refused"), [("9", True), ("8", False), ("x9", False), ("", False)])
def test_a_download_whose_content_length_is_over_the_cap_is_refused_before_its_body(length: str, refused: bool) -> None:
    """A `2xx` whose `Content-Length` names more than the cap is `FileTooLarge` before any of its body is read; a length
    within the cap, or one that is no whole number, leaves it to the cap that counts the bytes as they arrive."""
    read: list[bytes] = []

    async def counted() -> AsyncIterator[bytes]:
        for part in (b"abcd", b"efgh"):
            read.append(part)
            yield part

    headers = {"Content-Length": length} if length else {}
    telegram = Telegram(httpx.Response(200, headers=headers, content=counted()))
    if refused:
        assert isinstance(failure(telegram, lambda client: client.download(PATH, 8)), FileTooLarge)
        assert read == []
    else:
        assert call(telegram, lambda client: client.download(PATH, 8)) == b"abcdefgh"
        assert len(read) == 2


def test_a_download_past_its_total_bound_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A body whose second chunk never comes has not ended within `DOWNLOAD_MAX_S` (patched small): `unreachable`,
    without the URL. Only the outcome is checked: a body that waits forever cannot end the test any other way than by
    the bound."""
    monkeypatch.setattr(client_module, "DOWNLOAD_MAX_S", 0.05)

    async def stalled() -> AsyncIterator[bytes]:
        yield b"a"
        await asyncio.Event().wait()  # never set
        yield b"b"

    error = failure(Telegram(httpx.Response(200, content=stalled())), lambda client: client.download(PATH))
    assert error.kind == "unreachable"
    assert_clean(error)


def test_a_get_file_past_its_total_bound_is_unreachable() -> None:
    """`getFile` is bounded as a whole by the options' `timeout` (here 0.05 s), not only per read: an answer whose
    second chunk never comes is `unreachable`, without the URL - so a voice message holds the poller at most for
    `getFile`, `DOWNLOAD_MAX_S` and the guest link's voice timeout."""

    async def stalled() -> AsyncIterator[bytes]:
        yield b'{"ok": true, '
        await asyncio.Event().wait()  # never set
        yield b'"result": {}}'

    async def body() -> None:
        telegram = Telegram(httpx.Response(200, content=stalled()))
        options = TelegramOptions(transport=httpx.MockTransport(telegram), timeout=0.05)
        async with TelegramClient(TOKEN, options) as client:
            with pytest.raises(TelegramError) as caught:
                await client.get_file("f1")
        assert caught.value.kind == "unreachable"
        assert_clean(caught.value)

    asyncio.run(body())


def test_a_voice_message_holds_the_poller_about_820_s() -> None:
    """The worst case the docs name (05-runner section 17.8, ADR-835 section 4): `getFile`, the download and the
    hand-over, each bounded as a whole, and the fixed text after the hand-over, whose `sendMessage` the client's
    timeout bounds per phase of the request (connect, write, each read)."""
    timeout = TelegramOptions().timeout
    assert (timeout, DOWNLOAD_MAX_S, VOICE_TIMEOUT_S) == (30, 180, 580)
    assert timeout + DOWNLOAD_MAX_S + VOICE_TIMEOUT_S + timeout == 820


def test_a_download_slower_than_its_total_bound_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every read is within its own timeout, but the whole download is not within `DOWNLOAD_MAX_S`: `unreachable`,
    without the URL; one within the bound is the file. The slow body needs twice its bound, so a slower machine changes
    nothing; the quick one keeps the real bound."""
    assert DOWNLOAD_MAX_S > DOWNLOAD_TIMEOUT_S
    slow = Telegram(httpx.Response(200, content=chunks(b"a", b"b", b"c", b"d", pause=0.1)))
    with monkeypatch.context() as patch:
        patch.setattr(client_module, "DOWNLOAD_MAX_S", 0.2)
        error = failure(slow, lambda client: client.download(PATH))
    assert error.kind == "unreachable"
    assert_clean(error)
    quick = Telegram(httpx.Response(200, content=chunks(b"a", b"b", pause=0.01)))
    assert call(quick, lambda client: client.download(PATH)) == b"ab"


def test_download_takes_exactly_the_limit_and_refuses_one_byte_more() -> None:
    assert call(Telegram(httpx.Response(200, content=b"a" * 8)), lambda client: client.download(PATH, 8)) == b"a" * 8
    error = failure(Telegram(httpx.Response(200, content=b"a" * 9)), lambda client: client.download(PATH, 8))
    assert isinstance(error, FileTooLarge)
    assert (error.kind, error.description) == ("bad_request", "file_too_large")


def test_the_default_bound_is_telegrams_20_mib() -> None:
    assert FILE_MAX_BYTES == 20 * 1024 * 1024
    data = b"\0" * (FILE_MAX_BYTES + 1)
    assert isinstance(failure(Telegram(httpx.Response(200, content=data)), lambda c: c.download(PATH)), FileTooLarge)


def test_an_empty_download_is_invalid() -> None:
    assert failure(Telegram(httpx.Response(200, content=b"")), lambda client: client.download(PATH)).kind == "invalid"


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (refused(404, description="Not Found"), "invalid"),
        (refused(401, description="Unauthorized"), "unauthorized"),
        (httpx.Response(502, content=b"<html>bad gateway</html>"), "server"),
        (httpx.Response(404, content=b"x" * 100), "invalid"),
    ],
)
def test_a_refused_download_takes_the_kind_of_its_status(answer: httpx.Response, kind: str) -> None:
    """The kind of its status, and the status itself: a `404` is `invalid` like any other unknown status, and only
    `status` tells it apart (the inbound side answers it like a `400`)."""
    error = failure(Telegram(answer), lambda client: client.download(PATH))
    assert (error.kind, error.status) == (kind, answer.status_code)


def test_a_failure_without_an_answer_has_no_status() -> None:
    assert failure(Telegram(httpx.ReadTimeout), lambda client: client.download(PATH)).status is None


def test_a_refusal_larger_than_the_bound_is_classified_without_its_body() -> None:
    error = failure(Telegram(httpx.Response(500, content=b"y" * 20)), lambda client: client.download(PATH, 8))
    assert (error.kind, error.description) == ("server", None)


def test_an_error_body_is_read_only_up_to_the_api_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal is no file: its body is read up to `MAX_BODY_BYTES` at most, also when the file's cap is larger, and
    one over it is classified without its body."""
    monkeypatch.setattr(client_module, "MAX_BODY_BYTES", 16)
    read: list[bytes] = []

    async def counted() -> AsyncIterator[bytes]:
        for part in (b"z" * 10, b"z" * 10, b"z" * 10):
            read.append(part)
            yield part

    error = failure(Telegram(httpx.Response(500, content=counted())), lambda client: client.download(PATH, 1000))
    assert (error.kind, error.description) == ("server", None)
    assert len(read) == 2  # not read past the chunk that crossed the bound


@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate, gzip"])
def test_an_encoded_download_is_refused_before_its_body_is_read(encoding: str) -> None:
    """A `Content-Encoding` other than identity would be bytes no voice file has as stored: the answer is `invalid`
    by its headers, and not one byte of its body is read, so no decoder runs and the cap only ever counts bytes as
    they arrive."""
    read: list[bytes] = []

    async def counted() -> AsyncIterator[bytes]:
        read.append(b"OggS-audio")
        yield b"OggS-audio"

    # a stream, not `content`: httpx would decode `content` at once (and fail, as it is no gzip)
    answer = httpx.Response(200, content=counted(), headers={"Content-Encoding": encoding})
    assert failure(Telegram(answer), lambda client: client.download(PATH)).kind == "invalid"
    assert read == []


@pytest.mark.parametrize("encoding", ["identity", " Identity ", ""])
def test_an_identity_download_is_the_file(encoding: str) -> None:
    answer = httpx.Response(200, stream=httpx.ByteStream(b"OggS-audio"), headers={"Content-Encoding": encoding})
    assert call(Telegram(answer), lambda client: client.download(PATH)) == b"OggS-audio"


def test_an_encoded_refusal_is_read_raw_and_classified_by_its_status() -> None:
    """A refusal's body is read as it arrives and never decoded (no decoder runs on what a server sends besides a
    file): one with a `Content-Encoding` is no JSON then, so it takes the kind and the status of its HTTP status,
    without a description. Every request asks for the bytes as stored, so Telegram's own refusals stay readable."""
    body = httpx.ByteStream(gzip.compress(b'{"ok": false, "description": "Bad Gateway"}'))
    answer = httpx.Response(502, stream=body, headers={"Content-Encoding": "gzip"})
    telegram = Telegram(answer)
    error = failure(telegram, lambda client: client.download(PATH))
    assert (error.kind, error.status, error.description) == ("server", 502, None)
    plain = httpx.Response(400, stream=httpx.ByteStream(b'{"ok": false, "description": "Bad Request: no"}'))
    error = failure(Telegram(plain), lambda client: client.get_file("f1"))
    assert (error.kind, error.description) == ("bad_request", "Bad Request: no")


def test_every_request_asks_for_the_bytes_as_stored() -> None:
    """Every method call as well as a download - `getFile`, `sendMessage`, `getUpdates` and the download:
    `Accept-Encoding: identity`, so an error body read raw stays readable."""
    telegram = Telegram(
        ok({"file_id": "f1", "file_path": PATH}),
        ok({"message_id": 1, "chat": {"id": 5}}),
        ok([]),
        httpx.Response(200, content=b"OggS-audio"),
    )

    async def every(client: TelegramClient) -> None:
        await client.get_file("f1")
        await client.send_message(5, "hi")
        await client.get_updates(0, 0)
        await client.download(PATH)

    call(telegram, every)
    assert [request.url.path.rsplit("/", 1)[-1] for request in telegram.requests] == [
        "getFile", "sendMessage", "getUpdates", PATH.rsplit("/", 1)[-1],
    ]  # fmt: skip
    assert {request.headers["Accept-Encoding"] for request in telegram.requests} == {"identity"}


@pytest.mark.parametrize(
    ("answer", "kind", "status"),
    [
        (ok_false(404, "Not Found"), "invalid", 404),
        (ok_false(400, "Bad Request: wrong file_id"), "bad_request", 400),
        (ok_false(None, "Unknown"), "invalid", 200),
    ],
    ids=["404", "400", "no_code"],
)
def test_an_ok_false_answer_takes_the_status_of_its_error_code(answer: httpx.Response, kind: str, status: int) -> None:
    """A `2xx` with `ok: false` takes the kind and the status of its `error_code` (its HTTP status when it names
    none): a `404` of `getFile` so answered is told apart by its status as one with the HTTP status `404`."""
    error = failure(Telegram(answer), lambda client: client.get_file("f1"))
    assert (error.kind, error.status) == (kind, status)


def test_a_download_that_fails_in_transport_is_unreachable_without_the_url() -> None:
    error = failure(Telegram(httpx.ReadTimeout), lambda client: client.download(PATH))
    assert error.kind == "unreachable"
    assert_clean(error)


def test_a_429_of_a_download_pauses_the_bot_and_a_paused_bot_downloads_nothing() -> None:
    now = [100.0]
    pause = Pause(clock=lambda: now[0])
    telegram = Telegram(refused(429, parameters={"retry_after": 7}))

    async def body() -> None:
        options = TelegramOptions(transport=httpx.MockTransport(telegram), pause=pause)
        async with TelegramClient(TOKEN, options) as client:
            with pytest.raises(TelegramError) as first:
                await client.download(PATH)
            assert (first.value.kind, first.value.retry_after) == ("rate_limited", 7.0)
            now[0] += 2
            with pytest.raises(TelegramError) as second:
                await client.download(PATH)
            assert (second.value.kind, second.value.retry_after) == ("rate_limited", 5.0)

    asyncio.run(body())
    assert len(telegram.requests) == 1


@pytest.mark.parametrize("path", ["../secret", "/abs", "a//b", ".x", "a b", ""])
def test_download_refuses_a_path_of_another_form_before_any_request(path: str) -> None:
    telegram = Telegram()
    with pytest.raises(ValueError, match="file path"):
        call(telegram, lambda client: client.download(path))
    assert telegram.requests == []


def test_a_closed_client_downloads_nothing() -> None:
    telegram = Telegram()

    async def body() -> None:
        client = TelegramClient(TOKEN, TelegramOptions(transport=httpx.MockTransport(telegram)))
        await client.aclose()
        with pytest.raises(RuntimeError, match="closed"):
            await client.download(PATH)

    asyncio.run(body())
    assert telegram.requests == []
