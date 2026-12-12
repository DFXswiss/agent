"""ADR-835 (Telegram step 2), inbound: a voice message of a linked account is downloaded and handed to the guest for its
transcription; files get the fixed text that they are not accepted yet; the bounds and every outcome of the download and
of the guest's transcription.

As `test_inbound`: the poller runs for real (`bridge.poll_once`) against the Bot API double (with `getFile` and the
download) through the runner's own Telegram client, the store is a real PostgreSQL, the guest is the delivery's double.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.guestlink import client as guestlink
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.telegram import bridge, client, inbound, media, store, texts
from agent_runner.telegram.bot import Account, Bot
from agent_runner.telegram.media import VOICE_MAX_SECONDS, Voice

from ..credentials.kit import ALICE
from .support import (
    BOT_ID,
    CHAT,
    EVENT,
    MAIN,
    OTHER_BOT_ID,
    OTHER_TOKEN,
    USER,
    Rig,
    bot_body,
    guest,
    message,
    ok,
    refusal,
    run,
)
from .test_inbound import kept_unknown, poll, ready, row, updates

AUDIO = b"OggS\x00fake-opus-audio"
OVER = client.FILE_MAX_BYTES + 1
"""One byte over Telegram's download bound."""
ENCODED = {"Content-Encoding": "gzip"}
"""The header of a download that is not the bytes as stored."""


async def unnamed(size: int, part: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """A body of `size` bytes in parts of `part` and without a `Content-Length` (sent chunked): only the cap that counts
    the bytes as they arrive can refuse it."""
    while size > 0:
        yield b"\0" * min(part, size)
        size -= part


def voice(update_id: int, file_id: str = "v1", *, duration: int = 12, size: int | None = None, **extra: Any) -> Any:
    """An update with a voice message of the linked account (as Telegram sends it: `file_id`, `duration`,
    `file_size`)."""
    found: dict[str, Any] = {
        "file_id": file_id,
        "file_unique_id": f"u-{file_id}",
        "duration": duration,
        "mime_type": "audio/ogg",
    }
    if size is not None:
        found["file_size"] = size
    return message(update_id, None, extra={"voice": found, **extra})


def test_a_voice_message_is_downloaded_and_handed_over_for_its_transcription(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audio reaches the guest's voice route with the update's event ID; nothing is answered in the chat (the
    orchestrator's answer comes by the mirror), and its caption is not read."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.updates = [voice(1, size=len(AUDIO), caption="not the prompt")]
        assert await poll(rig) == 0.0
        assert delivery.env.voices == [(MAIN, AUDIO)]
        assert delivery.env.handed == []
        assert rig.bot.sent == []
        assert (await updates(rig))[1] == (store.ACCEPTED, 1, EVENT)  # the pass, counted before its download
        assert [call for call in rig.bot.calls if call in ("getFile", "download")] == ["getFile", "download"]
        assert "not the prompt" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_files_get_the_text_that_they_are_not_accepted_yet(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A guest without the change `ADR-908` (an older golden) takes no file: a document, a photo and an audio file get
    the fixed text of ADR-835, one each, and nothing is downloaded or handed over (a guest with it: `test_files`)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch, files=False)
        rig.bot.updates = [
            message(1, None, extra={"document": {"file_id": "d1", "file_unique_id": "d"}, "caption": "see attached"}),
            message(2, None, extra={"photo": [{"file_id": "p1", "file_unique_id": "p", "width": 1, "height": 1}]}),
            message(3, None, extra={"audio": {"file_id": "a1", "file_unique_id": "a", "duration": 3}}),
            # an animation comes with a `document` too: it is no file, it gets the text-only answer
            message(4, None, extra={"animation": {"file_id": "g1"}, "document": {"file_id": "g1"}}),
        ]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)] * 3 + [(CHAT, texts.TEXT_ONLY)]
        assert (delivery.env.handed, delivery.env.voices, delivery.env.files) == ([], [], [])
        assert "getFile" not in rig.bot.calls
        assert {state for state, _a, _e in (await updates(rig)).values()} == {store.ANSWERED}

    run(store_dsn, monkeypatch, body)


def photo(update_id: int, album: object = None) -> Any:
    """An update with a photo of the linked account, in the album `album` (`media_group_id`) when one is named."""
    extra: dict[str, Any] = {"photo": [{"file_id": f"p{update_id}", "file_unique_id": "p", "width": 1, "height": 1}]}
    if album is not None:
        extra["media_group_id"] = album
    return message(update_id, None, extra=extra)


def test_an_album_of_files_gets_its_text_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram sends each picture of an album as an update of its own with the same `media_group_id`: one text per
    album, the album's other files settled without one; files without an album (or with a `media_group_id` that is no
    text) one text each."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch, files=False)
        rig.bot.updates = [photo(1, "g1"), photo(2, "g1"), photo(3, "g2"), photo(4, "g1"), photo(5), photo(6, 7)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)] * 4  # g1, g2, and the two without an album
        assert {state for state, _a, _e in (await updates(rig)).values()} == {store.ANSWERED}
        linked = Bot(version=1, bot_id=1, accounts=(Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),))
        picture = media.File(file_id="p1", name="photo.jpg", type="image/jpeg", size=None, kind="photo")
        found = inbound.Verdict(inbound.FILES, USER, CHAT, album="g1", message_id=1, file=picture)
        assert inbound.classify(photo(1, "g1"), linked) == found
        plain = inbound.Verdict(inbound.FILES, USER, CHAT, message_id=1, file=picture)
        assert inbound.classify(photo(1, ""), linked) == plain

    run(store_dsn, monkeypatch, body)


def video(update_id: int, album: object = None) -> Any:
    """An update with a video of the linked account, in the album `album` (`media_group_id`) when one is named."""
    extra: dict[str, Any] = {"video": {"file_id": f"m{update_id}", "file_unique_id": "m", "duration": 3}}
    if album is not None:
        extra["media_group_id"] = album
    return message(update_id, None, extra=extra)


def test_an_album_of_videos_gets_the_text_only_answer_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An album of videos gets one text-only answer, its other videos settled without one; an album of photos and
    videos gets each of the two texts once; videos without an album one answer each."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch, files=False)
        rig.bot.updates = [video(1, "g1"), video(2, "g1"), photo(3, "g2"), video(4, "g2"), video(5, "g2"), video(6)]
        rig.bot.updates.append(video(7))
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [
            (CHAT, texts.TEXT_ONLY),
            (CHAT, texts.FILES_NOT_YET),
            (CHAT, texts.TEXT_ONLY),
            (CHAT, texts.TEXT_ONLY),
            (CHAT, texts.TEXT_ONLY),
        ]
        assert {state for state, _a, _e in (await updates(rig)).values()} == {store.ANSWERED}
        linked = Bot(version=1, bot_id=1, accounts=(Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),))
        assert inbound.classify(video(1, "g1"), linked) == inbound.Verdict(inbound.TEXT_ONLY, USER, CHAT, album="g1")
        assert inbound.classify(video(1), linked) == inbound.Verdict(inbound.TEXT_ONLY, USER, CHAT)

    run(store_dsn, monkeypatch, body)


def test_the_albums_answered_are_bounded_and_a_pause_does_not_count_one(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At most `ALBUMS_MAX` albums are kept, the oldest dropped first: a file of a dropped album gets the text again. A
    text Telegram refused for the bot's pause does not mark its album answered: the album's next file is kept as well,
    and after the pause the album gets its text once."""
    assert inbound.ALBUMS_MAX == 256

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch, files=False)
        monkeypatch.setattr(inbound, "ALBUMS_MAX", 1)
        rig.bot.updates = [photo(1, "g1"), photo(2, "g2"), photo(3, "g1")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)] * 3  # g1 was dropped for g2
        rig.bot.sent.clear()
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [photo(4, "g3"), photo(5, "g3")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert (await updates(rig))[4][0] == store.HELD
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)]
        assert ((await updates(rig))[4][0], (await updates(rig))[5][0]) == (store.ANSWERED, store.ANSWERED)

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("update", "text"),
    [
        (voice(1, duration=VOICE_MAX_SECONDS + 1), texts.VOICE_TOO_LONG),
        (voice(1, size=client.FILE_MAX_BYTES + 1), texts.FILE_TOO_LARGE),
    ],
    ids=["too_long", "too_large"],
)
def test_a_voice_message_over_a_bound_telegram_names_is_answered_before_any_download(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, update: Any, text: str
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [update]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, text)]
        assert "getFile" not in rig.bot.calls
        assert delivery.env.voices == []
        assert (await updates(rig))[1][0] == store.ANSWERED
        assert f"answered owner={ALICE} update_id=1 session_id={MAIN} attempts=1 reason=too_long_or_large" in (
            rig.env.log()
        )

    run(store_dsn, monkeypatch, body)


def test_a_download_that_fails_for_now_then_for_good_logs_its_not_fetched_settle(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voice message whose download fails for now (a server error) and then for good (`404`): held, then "could not
    be fetched" as a reply to it, and the settle is logged with the download's kind."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.scripted["download"] = [httpx.Response(502, content=b"bad gateway"), httpx.Response(404)]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) > 0
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.NOT_FETCHED)]
        assert rig.bot.replies == [{"message_id": 1, "allow_sending_without_reply": True}]
        settled = [line for line in rig.env.log().splitlines() if "not_fetched owner=" in line]
        assert len(settled) == 1
        prefix = f"runner.telegram not_fetched owner={ALICE} update_id=1 session_id={MAIN}"
        assert settled == [f"{prefix} attempts=2 reason=download_invalid"]  # a `404` is of the kind `invalid`

    run(store_dsn, monkeypatch, body)


def test_exactly_the_bounds_are_transcribed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.updates = [voice(1, duration=VOICE_MAX_SECONDS, size=client.FILE_MAX_BYTES)]
        assert await poll(rig) == 0.0
        assert delivery.env.voices == [(MAIN, AUDIO)]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("scripted", "text"),
    [
        ({"getFile": [ok({"file_path": "voice/v1.oga", "file_size": OVER})]}, texts.FILE_TOO_LARGE),
        ({"download": [httpx.Response(200, content=b"\0" * OVER)]}, texts.FILE_TOO_LARGE),  # its `Content-Length`
        ({"download": [httpx.Response(200, content=unnamed(OVER))]}, texts.FILE_TOO_LARGE),  # no length: the cap
        ({"getFile": [refusal(400, "Bad Request: file is too big")]}, texts.FILE_TOO_LARGE),
        ({"getFile": [refusal(400, "Bad Request: wrong file_id")]}, texts.NOT_FETCHED),
        ({"download": [refusal(400, "Bad Request")]}, texts.NOT_FETCHED),
        ({"download": [refusal(404, "Not Found")]}, texts.NOT_FETCHED),  # a file path Telegram no longer serves
        ({"getFile": [refusal(404, "Not Found")]}, texts.NOT_FETCHED),
        # a `200` with `ok: false` and the `error_code` 404, and an answer that names no usable `file_path`
        ({"getFile": [httpx.Response(200, json={"ok": False, "error_code": 404})]}, texts.NOT_FETCHED),
        ({"getFile": [ok({"file_id": "v1", "file_path": "../v1.oga"})]}, texts.NOT_FETCHED),
        ({"download": [httpx.Response(200, stream=httpx.ByteStream(AUDIO), headers=ENCODED)]}, None),
    ],
    ids=[
        "get_file_size", "download_length", "download_cap", "too_big", "wrong_file", "download_refused",
        "download_gone", "file_gone", "ok_false_404", "no_file_path", "encoded",
    ],
)  # fmt: skip
def test_a_voice_message_telegram_will_not_give_gets_its_text(
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    scripted: dict[str, list[Any]],
    text: str | None,
) -> None:
    """Larger than Telegram's bound by `getFile`'s size, by the download's `Content-Length` (refused before its body),
    by the cap that counts a body without a length as it arrives, or by Telegram's own refusal: "too large"; any other
    `400` and a `404` of `getFile` or the download (also a `200` with `ok: false` and the `error_code` 404), and a
    `getFile` answer without a usable `file_path`: "could not be fetched" (`texts.NOT_FETCHED`: Telegram will not
    give the file, so it can only be sent again - not "not delivered", which says the orchestrator
    did not get it). Nothing was handed over. A download with a `Content-Encoding` other than identity is refused, not
    decoded (`invalid`): kept for a later pass, without a text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.scripted.update(scripted)
        rig.bot.updates = [voice(1)]
        if text is None:
            assert await poll(rig) == bridge.HOLD_S
            assert (rig.bot.sent, delivery.env.voices) == ([], [])
            assert (await updates(rig))[1][:2] == (store.HELD, 1)
            assert "voice_download_failed owner=" in rig.env.log()
            assert "kind=invalid" in rig.env.log()
            return
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, text)]
        assert delivery.env.voices == []
        assert (await updates(rig))[1] == (store.ANSWERED, 1, None)  # the pass, counted before its download
        # the settle is logged with the download's reason
        word = "answered" if text == texts.FILE_TOO_LARGE else "not_fetched"
        reason = DOWNLOAD_REASONS[request.node.callspec.id]
        assert f"{word} owner={ALICE} update_id=1 session_id={MAIN} attempts=1 reason={reason}\n" in rig.env.log()

    run(store_dsn, monkeypatch, body)


DOWNLOAD_REASONS = {
    "get_file_size": "download_too_large",
    "download_length": "download_too_large",
    "download_cap": "download_too_large",
    "too_big": "download_too_large",
    "wrong_file": "download_bad_request",
    "download_refused": "download_bad_request",
    "download_gone": "download_invalid",
    "file_gone": "download_invalid",
    "ok_false_404": "download_invalid",
    "no_file_path": "download_file_unavailable",
}
"""The reason of each settle of a download that failed for good (`test_a_voice_message_telegram_will_not_give_...`):
the kind of Telegram's answer (a `404` is `invalid`), or a file too large or unavailable."""


@pytest.mark.parametrize("failure", ["unreachable", "timeout", "server", "rate_limited"])
def test_a_download_that_fails_for_now_keeps_the_update(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Telegram unreachable, a timeout, a server error or a `429`: nothing was handed over, so the update is kept
    without an unknown outcome and downloaded again at a later pass - after the bot's pause, and after `VOICE_HOLD_S`
    when the download did not reach Telegram or ran out of time (it may have taken `DOWNLOAD_MAX_S`), never before."""
    spaced = failure in ("unreachable", "timeout")

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        answer: Any = {
            "unreachable": "unreachable",
            "timeout": "timeout",
            "server": httpx.Response(502, content=b"bad gateway"),
            "rate_limited": refusal(429, retry_after=3),
        }[failure]
        rig.bot.scripted["download"] = [answer]
        rig.bot.updates = [voice(1)]
        wait = await poll(rig)
        assert wait == inbound.VOICE_HOLD_S if spaced else 0 < wait < inbound.VOICE_HOLD_S
        assert delivery.env.voices == []
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, False)]
        assert "voice_download_failed owner=" in rig.env.log()
        line = next(line for line in rig.env.log().splitlines() if "held owner=" in line)
        assert line.startswith("runner.telegram held owner=")
        kind = {"timeout": "unreachable"}.get(failure, failure)  # a timeout is a download that did not reach Telegram
        assert line.endswith(f" attempt=1 reason=download_{kind}")
        rig.env.clock.now += 3
        if spaced:  # within the voice hold's wait: kept, not downloaded again
            assert await poll(rig) == inbound.VOICE_HOLD_S - 3
            assert rig.bot.calls.count("download") == 1
            assert (await updates(rig))[1][:2] == (store.HELD, 2)
            rig.env.clock.now += inbound.VOICE_HOLD_S - 3
        assert await poll(rig) == 0.0
        assert delivery.env.voices == [(MAIN, AUDIO)]
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_revoked_token_on_the_download_stops_the_bridge(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.scripted["getFile"] = [refusal(401, "Unauthorized")]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).state == "token_revoked"
        assert delivery.env.voices == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("cause", "text"),
    [
        ("untranscribable", texts.UNTRANSCRIBABLE),
        ("voice_too_long", texts.VOICE_TOO_LONG),
        ("invalid_argument", texts.NOT_DELIVERED),
    ],
)
def test_a_voice_message_the_guest_did_not_transcribe_gets_its_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, cause: str, text: str
) -> None:
    """The guest's `request_invalid`: nothing was sent, so the chat is told why - or "may not have arrived" once an
    earlier hand-over of the update had an unknown outcome."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid", cause=cause)] * 2
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, text)]
        assert (await updates(rig))[1][0] == store.ANSWERED
        await kept_unknown(rig, 2)
        rig.bot.updates = [voice(2)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent[1:] == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[2][0] == store.UNCERTAIN

    run(store_dsn, monkeypatch, body)


def test_a_failed_call_of_the_transcription_holds_the_voice_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest's `503 unavailable` with the cause `transcriber_unavailable` (its unit could not be run, did not start,
    or the script failed by itself): nothing was sent and nothing about the audio is known, so the update is held -
    without an unknown outcome and without a text - and neither downloaded nor handed over again before
    `VOICE_HOLD_S` (the poller waits that long, not `HOLD_S`); after it, it is handed over again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [UNAVAILABLE]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, False)]
        assert rig.bot.sent == []
        held = f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1"
        assert f"{held} reason=guest_unavailable_transcriber_unavailable" in rig.env.log()
        rig.env.clock.now += inbound.VOICE_HOLD_S - 1  # a pass before the wait ran out: nothing downloaded
        assert await poll(rig) == bridge.HOLD_S  # the poller's own pause is longer than the 1 s left
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (1, 1)
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 2, False)]
        assert f"{held.replace('attempt=1', 'attempt=2')} reason=voice_wait" in rig.env.log()  # that pass, logged too
        rig.env.clock.now += 1
        assert await poll(rig) == 0.0
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (2, 2)
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_transcription_that_keeps_failing_ends_after_its_failed_calls_in_a_row(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest whose transcription's call fails every time: `MAX_UNAVAILABLE_HOLDS` hand-overs, one every
    `VOICE_HOLD_S` (the voice message is not downloaded every `HOLD_S`), then "not delivered" - nothing was ever sent -,
    and the owner's text behind it, which waited for it, is handed over in the same pass."""
    assert inbound.MAX_UNAVAILABLE_HOLDS == 5

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [UNAVAILABLE] * inbound.MAX_UNAVAILABLE_HOLDS
        rig.bot.updates = [voice(1), message(2, "later")]
        start = rig.env.clock.now
        while (wait := await poll(rig)) != 0.0:
            assert wait == inbound.VOICE_HOLD_S
            assert (rig.bot.sent, delivery.env.handed) == ([], [])
            rig.env.clock.now += wait
        assert len(delivery.env.voices) == rig.bot.calls.count("download") == inbound.MAX_UNAVAILABLE_HOLDS
        assert rig.env.clock.now - start == (inbound.MAX_UNAVAILABLE_HOLDS - 1) * inbound.VOICE_HOLD_S
        assert rig.bot.sent == [(CHAT, texts.NOT_DELIVERED)]
        assert rig.bot.replies == [{"message_id": 1, "allow_sending_without_reply": True}]  # to the voice message
        assert f"not_delivered owner={ALICE} update_id=1 session_id={MAIN} attempts=" in rig.env.log()
        assert "reason=guest_unavailable_transcriber_unavailable" in rig.env.log().split("not_delivered")[-1]
        assert [text for _session, text in delivery.env.handed] == ["later"]
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.ANSWERED, store.ACCEPTED)

    run(store_dsn, monkeypatch, body)


def test_another_outcome_between_failed_calls_starts_their_count_anew(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count is of failed calls in a row: one short of the bound, then an outcome nobody can tell, then the whole
    bound again - twice the bound of hand-overs in all, then "may not have arrived" (the lost answer may have sent the
    prompt)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        bound = inbound.MAX_UNAVAILABLE_HOLDS
        delivery.env.failures = [*[UNAVAILABLE] * (bound - 1), GuestUnreachable("orchestrator"), *[UNAVAILABLE] * bound]
        rig.bot.updates = [voice(1)]
        while (wait := await poll(rig)) != 0.0:
            assert rig.bot.sent == []
            rig.env.clock.now += wait
        assert len(delivery.env.voices) == 2 * bound
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("failure", ["unreachable", "server"])
def test_a_failed_download_between_failed_calls_keeps_their_count(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A download that fails between two `transcriber_unavailable` answers hands nothing over: it keeps their count in
    a row - one that did not reach Telegram (spaced by `VOICE_HOLD_S`) as a server error -, so the bound-th failed call
    settles the voice message with "not delivered", after the bound of hand-overs, not twice as many."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        bound = inbound.MAX_UNAVAILABLE_HOLDS
        delivery.env.failures = [UNAVAILABLE] * bound
        rig.bot.updates = [voice(1)]
        for _ in range(bound - 1):
            assert await poll(rig) == inbound.VOICE_HOLD_S
            rig.env.clock.now += inbound.VOICE_HOLD_S
        (held,) = inbound._voice_waits(rig.context).values()
        assert held.unavailable == bound - 1
        rig.bot.scripted["download"] = [
            "unreachable" if failure == "unreachable" else httpx.Response(502, content=b"bad gateway")
        ]
        wait = await poll(rig)
        assert len(delivery.env.voices) == bound - 1  # the failed download handed nothing over
        (kept,) = inbound._voice_waits(rig.context).values()
        assert (kept.unavailable, kept.budget) == (bound - 1, False)
        if failure == "unreachable":
            assert (wait, kept.next_at) == (inbound.VOICE_HOLD_S, rig.env.clock.now + inbound.VOICE_HOLD_S)
        rig.env.clock.now += wait
        assert await poll(rig) == 0.0
        assert len(delivery.env.voices) == bound
        assert rig.bot.sent == [(CHAT, texts.NOT_DELIVERED)]
        assert (await updates(rig))[1][0] == store.ANSWERED

    run(store_dsn, monkeypatch, body)


def test_a_pass_in_the_bots_pause_neither_downloads_nor_counts(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bot's pause after a `429` holds when the voice message's turn comes (set here after the poller's own check):
    no `getFile`, no download and no pass counted - the update is kept; after the pause it is downloaded and handed
    over, and that pass is its first."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        paused = [True]
        entered: list[bool] = []
        real_paused, real_prompt = client.TelegramClient.paused, inbound._prompt

        def pause_of_the_client(self: client.TelegramClient) -> float:
            return 5.0 if paused[0] and entered else real_paused(self)

        async def prompt(item: Any) -> bool:
            entered.append(True)
            return await real_prompt(item)

        monkeypatch.setattr(client.TelegramClient, "paused", pause_of_the_client)
        monkeypatch.setattr(inbound, "_prompt", prompt)
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == bridge.HOLD_S
        assert ("getFile" in rig.bot.calls, delivery.env.voices) == (False, [])
        found = await rig.rows("SELECT state, attempts FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 0)]
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason=bot_paused" in rig.env.log()
        paused[0] = False
        rig.env.clock.now += bridge.HOLD_S
        assert await poll(rig) == 0.0
        assert len(delivery.env.voices) == 1
        assert (await updates(rig))[1][:2] == (store.ACCEPTED, 1)

    run(store_dsn, monkeypatch, body)


def test_a_voice_message_in_progress_after_a_failed_call_gets_its_whole_budget(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait after `transcriber_unavailable` has no budget: a `voice_in_progress` after it starts the budget of
    `VOICE_HOLD_MAX_S` then, not at the failed call."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [UNAVAILABLE, BUSY]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == inbound.VOICE_HOLD_S
        (wait,) = inbound._voice_waits(rig.context).values()
        assert (wait.budget, wait.unknown, wait.until) == (True, True, rig.env.clock.now + inbound.VOICE_HOLD_MAX_S)

    run(store_dsn, monkeypatch, body)


def test_the_transcription_cause_holds_only_a_voice_message(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The text route never transcribes: an `unavailable` of a text is an unknown outcome whatever its cause, also one
    named `transcriber_unavailable` - kept with `unknown` set, never as a voice message's failed transcription."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        failed = GuestRefused("orchestrator", 503, "unavailable", cause=inbound.TRANSCRIBER_UNAVAILABLE)
        delivery.env.failures = [failed]
        rig.bot.updates = [message(1)]
        assert await poll(rig) == bridge.HOLD_S
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, True)]
        assert delivery.env.voices == []

    run(store_dsn, monkeypatch, body)


def test_an_unknown_outcome_hands_the_same_voice_message_over_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lost answer of the guest (the transcription may have been sent as a prompt): after `VOICE_HOLD_S` the audio is
    downloaded again and handed over with the same event ID; the hub's `prompt_taken` settles it without a second
    prompt."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        taken = GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")
        delivery.env.failures = [GuestUnreachable("orchestrator"), taken]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert len(delivery.env.voices) == 2
        assert len(set(delivery.env.prompt_ids)) == 1
        assert rig.bot.calls.count("download") == 2
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("failure", "unknown", "text"),
    [
        (GuestUnreachable("orchestrator"), True, texts.MAY_NOT_HAVE_ARRIVED),  # an outcome nobody can tell
        (GuestRefused("orchestrator", 503, "unavailable", cause="tool_failed"), True, texts.MAY_NOT_HAVE_ARRIVED),
        (GuestRefused("orchestrator", 404, "not_found"), False, texts.NOT_DELIVERED),  # `KEEP`
        (
            GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting"),
            False,
            texts.NOT_DELIVERED,
        ),
    ],
    ids=["unreachable", "unavailable", "not_found", "starting"],
)
def test_every_hold_after_a_hand_over_of_a_voice_message_is_spaced_by_the_voice_hold(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failure: Exception, unknown: bool, text: str
) -> None:
    """An outcome nobody can tell and a refusal that keeps the update (`KEEP`): the voice message is neither downloaded
    nor handed over again before `VOICE_HOLD_S` (a pass before it downloads nothing), and `MAX_HOLDS` still ends the
    hold - `MAX_HOLDS` hand-overs, then "may not have arrived" after an unknown outcome, else "not delivered"."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [failure] * (inbound.MAX_HOLDS + 5)
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, unknown)]
        rig.env.clock.now += inbound.VOICE_HOLD_S - 10  # a pass before the wait ran out: nothing downloaded
        assert await poll(rig) == 10.0
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (1, 1)
        rig.env.clock.now += 10
        while (wait := await poll(rig)) != 0.0:
            assert wait == inbound.VOICE_HOLD_S
            assert rig.bot.sent == []
            rig.env.clock.now += wait
        # the pass before the wait counted as one of the `MAX_HOLDS` passes, without a hand-over
        assert len(delivery.env.voices) == rig.bot.calls.count("download") == inbound.MAX_HOLDS - 1
        assert rig.bot.sent == [(CHAT, text)]

    run(store_dsn, monkeypatch, body)


BUSY = GuestRefused("orchestrator", 409, "state_conflict", cause=inbound.VOICE_IN_PROGRESS)
"""The guest's answer while a former hand-over of the same voice message still transcribes."""
TRANSCRIBER_BUSY = GuestRefused("orchestrator", 409, "state_conflict", cause=inbound.TRANSCRIBER_BUSY)
"""The guest's answer while it transcribes another voice message."""
UNAVAILABLE = GuestRefused("orchestrator", 503, "unavailable", cause=inbound.TRANSCRIBER_UNAVAILABLE)
"""The guest's answer when the transcription's call failed."""


def test_a_hand_over_still_running_in_the_guest_waits_without_a_new_download(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest's `state_conflict` with the cause `voice_in_progress`: the update is kept without a text and with an
    unknown outcome, the poller comes back after `VOICE_HOLD_S` (not `HOLD_S`), and a pass before that downloads and
    hands over nothing; after it the voice message is downloaded and handed over again with the same event ID."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, True)]
        assert (rig.bot.calls.count("download"), len(delivery.env.voices), rig.bot.sent) == (1, 1, [])
        rig.env.clock.now += inbound.VOICE_HOLD_S - 1  # a pass before the wait ran out: nothing downloaded or sent
        assert await poll(rig) == bridge.HOLD_S
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (1, 1)
        rig.env.clock.now += 1
        assert await poll(rig) == 0.0
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (2, 2)
        assert len(set(delivery.env.prompt_ids)) == 1
        assert rig.bot.sent == []
        assert inbound.voice_wait(rig.context, ALICE, BOT_ID, 1) == 0.0  # settled: no wait left for the poller
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_a_download_that_does_not_reach_telegram_keeps_the_budget_of_a_hand_over_still_running(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`voice_in_progress`, then a download that does not reach Telegram, then a hand-over that is `voice_in_progress`
    again: the failed download moves only the next pass (`VOICE_HOLD_S`); the budget of `VOICE_HOLD_MAX_S` from the
    first refusal and its unknown outcome stay, so a failed download never starts the budget anew."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY, BUSY]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        (first,) = inbound._voice_waits(rig.context).values()
        assert (first.budget, first.unknown) == (True, True)
        rig.bot.scripted["download"] = ["unreachable"]
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == inbound.VOICE_HOLD_S
        (spaced,) = inbound._voice_waits(rig.context).values()
        assert (spaced.until, spaced.budget, spaced.unknown) == (first.until, True, True)
        assert spaced.next_at == rig.env.clock.now + inbound.VOICE_HOLD_S
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == inbound.VOICE_HOLD_S
        (again,) = inbound._voice_waits(rig.context).values()
        assert (again.until, again.budget, again.unknown) == (first.until, True, True)
        assert (rig.bot.calls.count("download"), len(delivery.env.voices)) == (3, 2)
        assert (await updates(rig))[1][:2] == (store.HELD, 3)

    run(store_dsn, monkeypatch, body)


def test_a_hand_over_still_running_is_kept_for_its_budget_then_may_not_have_arrived(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest that answers `voice_in_progress` every time: the update is handed over every `VOICE_HOLD_S` for at
    least `guestlink.VOICE_TIMEOUT_S` (the most a former hand-over can still run) - far past what `MAX_HOLDS` passes of
    `HOLD_S` would give it -, then settled with "may not have arrived" (that hand-over may still send the prompt)."""
    budget, every = inbound.VOICE_HOLD_MAX_S, inbound.VOICE_HOLD_S
    assert budget >= guestlink.VOICE_TIMEOUT_S
    assert inbound.MAX_HOLDS * bridge.HOLD_S < guestlink.VOICE_TIMEOUT_S  # why the budget is its own

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY] * 100
        rig.bot.updates = [voice(1)]
        start = rig.env.clock.now
        while (wait := await poll(rig)) != 0.0:
            assert wait == every
            assert rig.bot.sent == []
            rig.env.clock.now += wait
        assert rig.env.clock.now - start >= guestlink.VOICE_TIMEOUT_S
        handed = math.ceil(budget / every) + 1
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (handed, handed)
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN

    run(store_dsn, monkeypatch, body)


def test_another_voice_message_being_transcribed_holds_this_one_without_an_unknown_outcome(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guest's `state_conflict` with the cause `transcriber_busy` (it transcribes another voice message, one at a
    time): nothing was sent for this one, so it is kept without an unknown outcome, waits `VOICE_HOLD_S` like a voice
    message still in progress (also a pass before that keeps it without one), and its budget ends with "not delivered",
    never "may not have arrived"."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [TRANSCRIBER_BUSY] * 100
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 1, False)]
        rig.env.clock.now += 1  # a pass before the wait ran out: kept, still without an unknown outcome
        assert await poll(rig) == inbound.VOICE_HOLD_S - 1  # the rest of its wait
        found = await rig.rows("SELECT state, attempts, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, 2, False)]
        reason = "reason=guest_state_conflict_transcriber_busy"
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 {reason}" in rig.env.log()
        rig.env.clock.now += inbound.VOICE_HOLD_S
        while (wait := await poll(rig)) != 0.0:
            assert rig.bot.sent == []
            rig.env.clock.now += wait
        assert rig.bot.sent == [(CHAT, texts.NOT_DELIVERED)]
        assert (await updates(rig))[1][0] == store.ANSWERED
        settled = [line for line in rig.env.log().splitlines() if "not_delivered owner=" in line]
        assert len(settled) == 1
        assert settled[0].endswith(reason)

    run(store_dsn, monkeypatch, body)


def test_a_restart_does_not_make_the_voice_hold_endless(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The voice waits live in the daemon's memory: a restart (here: before every pass) starts a new budget of
    `VOICE_HOLD_MAX_S` each time, but the update's stored passes do not start anew, so after `MAX_VOICE_HOLDS` passes in
    all it is settled - "may not have arrived" after `voice_in_progress`; the last pass, without a wait in memory,
    settles it without a download or hand-over (`_voice_prompt`)."""
    assert inbound.MAX_VOICE_HOLDS == 81  # the 60 passes of `MAX_HOLDS` and the 21 waits of one budget
    assert math.ceil(inbound.VOICE_HOLD_MAX_S / inbound.VOICE_HOLD_S) == inbound.MAX_VOICE_HOLDS - inbound.MAX_HOLDS

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY] * (inbound.MAX_VOICE_HOLDS + 5)
        rig.bot.updates = [voice(1)]
        while (wait := await poll(rig)) != 0.0:
            assert rig.bot.sent == []
            inbound._voice_waits(rig.context).clear()  # the restart: its budget is gone, its passes are stored
            rig.env.clock.now += wait
        assert len(delivery.env.voices) == rig.bot.calls.count("download") == inbound.MAX_VOICE_HOLDS - 1
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        last = f"uncertain owner={ALICE} update_id=1 session_id={MAIN} attempts={inbound.MAX_VOICE_HOLDS}"
        assert f"{last} reason=max_voice_holds" in rig.env.log()
        assert "reason=guest_state_conflict_voice_in_progress" in rig.env.log()
        assert "not_delivered owner=" not in rig.env.log()  # it may have arrived: only `uncertain` is logged

    run(store_dsn, monkeypatch, body)


class Crash(BaseException):
    """The daemon ends in the middle of a pass (a crash, a kill): nothing after it runs, no hold is stored."""


@pytest.mark.parametrize("where", ["download", "hand_over"])
def test_a_crash_loop_during_a_voice_message_runs_into_its_stored_passes(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Each pass that downloads is counted before the download starts (`_count_pass`): a daemon that crashes in every
    pass - during the download, or during the hand-over (the update is then found `delivering`: its outcome is
    unknown) - and starts again without its waits settles the voice message after `MAX_VOICE_HOLDS` passes all the
    same, the last one without a download: "not delivered", or "may not have arrived" after a crash during a
    hand-over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        fetched: list[str] = []
        real = media.fetch

        async def fetch(found_client: client.TelegramClient, found: Voice) -> bytes:
            fetched.append(found.file_id)
            if where == "download":
                raise Crash
            return await real(found_client, found)

        monkeypatch.setattr(media, "fetch", fetch)
        if where == "hand_over":
            delivery.env.failures = [Crash() for _ in range(inbound.MAX_VOICE_HOLDS)]
        rig.bot.updates = [voice(1)]
        crashes = 0
        for _ in range(inbound.MAX_VOICE_HOLDS + 5):
            try:
                await poll(rig)
            except Crash:
                crashes += 1
                inbound._voice_waits(rig.context).clear()  # the restart after the crash
                continue
            break
        assert len(fetched) == crashes == inbound.MAX_VOICE_HOLDS - 1  # the last pass downloads nothing
        unknown = where == "hand_over"
        assert len(delivery.env.voices) == (crashes if unknown else 0)
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED if unknown else texts.NOT_DELIVERED)]
        found = await rig.rows("SELECT state, attempts FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.UNCERTAIN if unknown else store.ANSWERED, crashes)]

    run(store_dsn, monkeypatch, body)


def test_the_stored_passes_end_a_voice_hold_whose_budget_is_still_in_memory(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voice message the guest still transcribes, with its wait and budget in memory, whose stored passes reach
    `MAX_VOICE_HOLDS` (here set on its row, as earlier holds of other kinds leave them): the `voice_in_progress` of that
    pass settles it with "may not have arrived" (`_voice_busy`), although its budget of `VOICE_HOLD_MAX_S` has not run
    out."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY] * 5
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        (wait,) = inbound._voice_waits(rig.context).values()
        assert wait.budget
        sql = "UPDATE runner.telegram_update SET attempts = %s WHERE update_id = 1 RETURNING 1"
        await rig.rows(sql, inbound.MAX_VOICE_HOLDS - 1)
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert rig.env.clock.now < wait.until  # the budget in memory would have kept it
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (2, 2)  # handed over, then settled
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_another_bots_update_with_the_same_id_has_no_wait_of_the_first(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Telegram numbers updates per bot: the owner's first bot leaves a voice wait for its update 1
    (`voice_in_progress`); after a record with another bot, that bot's own update 1 is downloaded and handed over at
    once through `_hand_over` - the wait is keyed by owner, bot and update ID, so the first bot's wait does not hold
    it."""

    async def body(rig: Rig) -> None:
        other = rig.telegram.add(OTHER_TOKEN, OTHER_BOT_ID)
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        assert list(inbound._voice_waits(rig.context)) == [(ALICE, BOT_ID, 1)]
        other.files["v1"] = AUDIO
        other.updates = [voice(1)]
        await rig.record(bot_body(OTHER_TOKEN, OTHER_BOT_ID), version=2)
        assert await poll(rig) == 0.0  # no time passed: only the first bot's wait would have held it
        assert other.calls.count("download") == 1
        assert len(delivery.env.voices) == 2
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert inbound._voice_waits(rig.context) == {}  # the first bot's went with the owner's update of the new one

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("pause", [3, 1000], ids=["short", "longer_than_the_budget"])
def test_a_final_text_kept_for_the_pause_goes_without_a_new_hand_over(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, pause: int
) -> None:
    """The budget of a voice message in progress ran out, but Telegram refused its final text for the bot's pause
    (`429`): at the pass after the pause only that text goes - the voice message is neither downloaded nor handed over
    again, also after a pause longer than `VOICE_HOLD_MAX_S` (the owed text's wait never expires by time)."""
    assert inbound.VOICE_HOLD_MAX_S < 1000

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [BUSY] * 100
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=pause)]
        rig.bot.updates = [voice(1)]
        handed: tuple[int, int] | None = None
        for _ in range(100):
            wait = await poll(rig)
            if handed is None and "kind=rate_limited" in rig.env.log():
                handed = (len(delivery.env.voices), rig.bot.calls.count("download"))
                assert (await updates(rig))[1][0] == store.HELD
            if rig.bot.sent:
                break
            rig.env.clock.now += max(wait, 1.0)
        expected = math.ceil(inbound.VOICE_HOLD_MAX_S / inbound.VOICE_HOLD_S) + 1
        assert handed == (expected, expected)
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == handed  # nothing again for the text
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert inbound._voice_waits(rig.context) == {}  # settled: its owed wait is dropped

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (GuestRefused("orchestrator", 400, "request_invalid", cause="untranscribable"), texts.UNTRANSCRIBABLE),
        (GuestRefused("orchestrator", 409, "state_conflict", cause="not_orchestrator"), texts.NOT_RUNNING),
    ],
    ids=["untranscribable", "not_orchestrator"],
)
def test_a_text_after_a_hand_over_kept_for_the_pause_is_owed_without_a_new_hand_over(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failure: GuestRefused, text: str
) -> None:
    """The guest's answer settles the voice message with a fixed text, but Telegram refuses it for the bot's pause
    (`429`): the text is owed, and the pass after the pause sends only it - one download and one hand-over in all."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [failure]
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) > 0
        assert (await updates(rig))[1][0] == store.HELD
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (1, 1)
        (owed,) = inbound._voice_waits(rig.context).values()
        assert owed.owed == text
        word, reason = (
            ("answered", "guest_request_invalid_untranscribable")
            if failure.error == "request_invalid"
            else ("not_running", "guest_state_conflict_not_orchestrator")
        )
        settle = f"{word} owner={ALICE} update_id=1 session_id={MAIN} attempts="
        assert settle not in rig.env.log()  # kept for the pause: not settled yet
        # Telegram refused the text for the pause (`429`): its hold is logged
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason=bot_paused" in rig.env.log()
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, text)]
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (1, 1)
        assert (await updates(rig))[1][0] == store.ANSWERED
        assert inbound._voice_waits(rig.context) == {}
        # the settle of the guest's refusal is logged once, after its owed text went
        logged = [line for line in rig.env.log().splitlines() if settle in line]
        assert len(logged) == 1
        assert logged[0].endswith(f"reason={reason}")

    run(store_dsn, monkeypatch, body)


async def owe_a_text(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Leave the voice message update 1 of the owner's bot held with an owed text ("untranscribable", refused for the
    bot's pause); the guest's double."""
    await ready(rig)
    delivery = guest(rig, monkeypatch)
    rig.bot.files["v1"] = AUDIO
    delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid", cause="untranscribable")]
    rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
    rig.bot.updates = [voice(1)]
    assert await poll(rig) > 0
    assert [wait.owed for wait in inbound._voice_waits(rig.context).values()] == [texts.UNTRANSCRIBABLE]
    return delivery


def test_a_text_telegram_refuses_for_the_token_is_owed_as_well(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The voice message's fixed text gets a `401` (the token was revoked): the bridge stops (`token_revoked`), the
    update is kept, and its text is owed (`_VoiceWait.owed`), so the bot's next token sends only that text - without a
    new download or hand-over (driven through a record with a new token of the same bot)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid", cause="untranscribable")]
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).state == "token_revoked"
        assert (await updates(rig))[1][0] == store.HELD
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (1, 1)
        (owed,) = inbound._voice_waits(rig.context).values()
        assert (owed.owed, owed.unknown, owed.budget) == (texts.UNTRANSCRIBABLE, False, False)
        # the owner records a new token of the same bot: Telegram offers the update again, and only its text goes
        fresh = rig.telegram.add(NEW_TOKEN, BOT_ID)
        fresh.files["v1"] = AUDIO
        fresh.updates = [voice(1)]
        await rig.record(bot_body(NEW_TOKEN, BOT_ID), version=2)
        for _ in range(3):
            await poll(rig)
            if fresh.sent:
                break
        assert fresh.sent == [(CHAT, texts.UNTRANSCRIBABLE)]
        assert (fresh.calls.count("getFile"), fresh.calls.count("download")) == (0, 0)
        assert len(delivery.env.voices) == 1
        assert (await updates(rig))[1][0] == store.ANSWERED
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


NEW_TOKEN = "123456789:FAKE-new-token-not-real-00000000000000"
"""A new token of the bot of `TOKEN` (the same `bot_id`)."""


def test_a_stopped_bridge_forgets_the_owners_voice_waits_and_albums(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Bridge.stop` ends the owner's service: its updates are not polled any more, so the owner's voice waits (also
    an owed text) and the albums answered go with it (`inbound.forget`); another owner's stay."""

    async def body(rig: Rig) -> None:
        await owe_a_text(rig, monkeypatch)
        albums = inbound._albums(rig.context)
        albums[(ALICE, CHAT, "g1", texts.FILES_NOT_YET)] = None
        albums[("bob", CHAT, "g1", texts.FILES_NOT_YET)] = None
        inbound._voice_waits(rig.context)[("bob", BOT_ID, 1)] = inbound._VoiceWait(until=0.0, next_at=0.0)
        await bridge.Bridge(rig.context).stop(ALICE)
        assert list(inbound._voice_waits(rig.context)) == [("bob", BOT_ID, 1)]
        assert list(albums) == [("bob", CHAT, "g1", texts.FILES_NOT_YET)]

    run(store_dsn, monkeypatch, body)


def test_an_owner_who_retires_here_has_the_voice_waits_and_albums_forgotten(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub names another session for the owner (`403`): the owner retires here and its updates are not polled any
    more, so the owner's voice waits (also an owed text) and the albums answered go (`inbound.forget`), as when the
    bridge stops; another owner's stay."""

    async def body(rig: Rig) -> None:
        await owe_a_text(rig, monkeypatch)
        albums = inbound._albums(rig.context)
        albums[(ALICE, CHAT, "g1", texts.FILES_NOT_YET)] = None
        albums[("bob", CHAT, "g1", texts.FILES_NOT_YET)] = None
        inbound._voice_waits(rig.context)[("bob", BOT_ID, 1)] = inbound._VoiceWait(until=0.0, next_at=0.0)
        rig.hub.status_refusals = [(403, {"error": "device_not_assigned"})]
        assert await bridge.report(rig.context, ALICE, force=True)
        assert (await row(rig)).retired
        assert list(inbound._voice_waits(rig.context)) == [("bob", BOT_ID, 1)]
        assert list(albums) == [("bob", CHAT, "g1", texts.FILES_NOT_YET)]

    run(store_dsn, monkeypatch, body)


def test_a_hand_over_still_running_when_the_owner_is_forgotten_keeps_no_wait(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner retires here (or the bridge stops) while a voice message's hand-over runs: `forget` drops the owner's
    waits and moves the owner's epoch on, so the hand-over's own answer (`voice_in_progress`, which keeps a wait) keeps
    nothing afterwards - the forget is not undone. The update itself stays held in the store."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        delivery.env.during_voice.append(lambda: inbound.forget(rig.context, ALICE))  # as at a retirement
        delivery.env.failures = [BUSY]
        rig.bot.updates = [voice(1)]
        await poll(rig)
        assert len(delivery.env.voices) == 1
        assert inbound._voice_waits(rig.context) == {}
        assert inbound._epochs(rig.context) == {ALICE: 1}
        assert (await updates(rig))[1][:2] == (store.HELD, 1)

    run(store_dsn, monkeypatch, body)


def test_an_album_answered_while_the_owner_is_forgotten_is_not_kept(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file of an album whose fixed text goes while the owner is forgotten (`forget` during the send): the album is
    not kept as answered afterwards, so nothing of the owner stays in memory; a later file of it gets the text again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch, files=False)
        answer = inbound._answer

        async def forgetting(item: Any, text: str) -> bool:
            settled = await answer(item, text)
            inbound.forget(rig.context, ALICE)
            return settled

        monkeypatch.setattr(inbound, "_answer", forgetting)
        rig.bot.updates = [photo(1, "g1")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)]
        assert inbound._albums(rig.context) == {}

    run(store_dsn, monkeypatch, body)


OTHER_SESSION = "01a00000-0000-7000-8000-00000000beef"
"""A main session the hub names after this device's (`Hub.serving`)."""


class HubMoves:
    """Run during each voice hand-over (`GuestEnv.during_voice`): notes how many statuses the hub had then (`asked`),
    and once the guest got `after` voice messages, the hub names another session for the owner (`Hub.serving`), so the
    next status is refused with `403`."""

    def __init__(self, voices: list[Any], rig: Rig, after: int) -> None:
        self.voices, self.rig, self.after = voices, rig, after
        self.asked: list[int] = []

    def __call__(self) -> None:
        self.asked.append(len(self.rig.hub.sessions))
        if len(self.voices) >= self.after:
            self.rig.hub.serving = OTHER_SESSION


def test_every_update_after_a_voice_message_waits_for_the_hub_to_take_the_status_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-over can take minutes: before every update that follows a voice message of the batch, the poller asks
    the hub again. Taken, the update is handled; refused (`403`: the hub names another session now), nothing more is
    handed over or confirmed, and Telegram keeps the rest for the device that serves."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        for file_id in ("v1", "v2", "v3"):
            rig.bot.files[file_id] = AUDIO
        rig.bot.updates = [voice(1), voice(2, "v2"), voice(3, "v3")]
        moves = HubMoves(delivery.env.voices, rig, 2)
        delivery.env.during_voice.append(moves)
        assert await poll(rig) == bridge.IDLE_S
        assert len(delivery.env.voices) == 2  # updates 1 and 2: update 2 was handed over after a status the hub took
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.ACCEPTED, store.ACCEPTED)
        assert 3 not in found  # neither handed over nor confirmed: Telegram keeps it
        assert (await row(rig)).update_offset == 3
        # one status between the hand-overs of updates 1 and 2, and one after update 2 (the `403` before update 3)
        first, second = moves.asked
        assert (second - first, len(rig.hub.sessions) - second) == (1, 1)

    run(store_dsn, monkeypatch, body)


def test_a_text_after_a_voice_message_is_not_handled_by_a_device_that_lost_the_owner(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voice message, then a text in the same batch; the hub moves the owner to another session while the voice
    message is handed over: the poller asks the hub before the text, gets `403`, and neither hands the text over nor
    confirms it - the voice message it settled while it served is confirmed and acknowledged at Telegram."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.updates = [voice(1), message(2, "after the voice message")]
        moves = HubMoves(delivery.env.voices, rig, 1)
        delivery.env.during_voice.append(moves)
        assert await poll(rig) == bridge.IDLE_S
        assert (len(delivery.env.voices), delivery.env.handed) == (1, [])
        found = await updates(rig)
        assert found[1][0] == store.ACCEPTED
        assert 2 not in found
        assert (await row(rig)).update_offset == 2
        (asked,) = moves.asked
        assert len(rig.hub.sessions) - asked == 1  # the status before the text, refused
        assert (await row(rig)).retired
        assert rig.bot.offsets[-1] == 2  # the device that just retired acknowledged the voice message's offset

    run(store_dsn, monkeypatch, body)


def test_only_a_voice_message_that_is_handed_over_makes_the_poller_ask_the_hub_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A voice message of a stranger (refused without an answer) and one longer than the bound (answered at once with
    its fixed text) take no time: no `serving` call follows them, so the pass asks the hub only before its long poll
    and before it handles the batch, and the text after them is handed over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        stranger = voice(1)
        stranger["message"]["from"]["id"] = USER + 1
        stranger["message"]["chat"]["id"] = CHAT + 1
        rig.bot.updates = [stranger, voice(2, duration=VOICE_MAX_SECONDS + 1), message(3, "a text")]
        asked = len(rig.hub.sessions)
        assert await poll(rig) == 0.0
        assert len(rig.hub.sessions) - asked == 2  # before the long poll and before the batch, none after a voice
        assert rig.bot.sent == [(CHAT, texts.VOICE_TOO_LONG)]
        assert [text for _session, text in delivery.env.handed] == ["a text"]
        assert "getFile" not in rig.bot.calls
        found = Bot(version=1, bot_id=BOT_ID, accounts=(Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),))
        assert bridge._voice(voice(4), found)
        assert not bridge._voice(stranger, found)
        assert not bridge._voice(voice(5, duration=VOICE_MAX_SECONDS + 1), found)

    run(store_dsn, monkeypatch, body)


def test_an_owed_text_goes_with_its_update_when_the_account_is_unlinked_in_the_pause(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account is unlinked during the bot's pause: the voice message's update now reads as a stranger's and is
    settled `refused` without a text - and its owed wait goes with it, whatever the verdict is now."""

    async def body(rig: Rig) -> None:
        await owe_a_text(rig, monkeypatch)
        await rig.record(bot_body(accounts=[]), version=2)
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == []
        assert (await updates(rig))[1][0] == store.REFUSED
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_a_restart_forgets_an_owed_text_and_hands_the_voice_message_over_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owed text lives in the daemon's memory: after a restart the next pass downloads and hands the voice message
    over again, the guest answers it again and its text goes - one more pass of the update's stored ones, which bound
    such repeats (`test_restarts_in_the_bots_pause_hand_a_voice_message_over_a_bounded_number_of_times`)."""

    async def body(rig: Rig) -> None:
        delivery = await owe_a_text(rig, monkeypatch)
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid", cause="untranscribable")]
        inbound._voice_waits(rig.context).clear()  # the restart
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (2, 2)
        assert rig.bot.sent == [(CHAT, texts.UNTRANSCRIBABLE)]
        assert (await updates(rig))[1][:2] == (store.ANSWERED, 2)  # each pass that downloaded counted once

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("unknown", [False, True], ids=["answered", "may_not_have_arrived"])
def test_restarts_in_the_bots_pause_hand_a_voice_message_over_a_bounded_number_of_times(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, unknown: bool
) -> None:
    """A restart in every pause of the bot (`429` on each fixed text): each forgets the owed text, so the next pass
    downloads and hands the voice message over again - until its stored passes reach `MAX_VOICE_HOLDS`; then it is
    settled with "not delivered" without a download, or "may not have arrived" once a hand-over of it had an unknown
    outcome."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        refused = GuestRefused("orchestrator", 400, "request_invalid", cause="untranscribable")
        lost: list[Exception] = [RuntimeError("the answer got lost")] if unknown else []  # an outcome nobody can tell
        delivery.env.failures = [*lost, *[refused] * inbound.MAX_VOICE_HOLDS]
        texts_refused = inbound.MAX_VOICE_HOLDS - 1 - len(lost)  # every pass but the last that handed over sent a text
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)] * texts_refused
        rig.bot.updates = [voice(1)]
        for _ in range(inbound.MAX_VOICE_HOLDS + 5):
            await poll(rig)
            if rig.bot.sent:
                break
            inbound._voice_waits(rig.context).clear()  # the restart in the bot's pause
            rig.env.clock.now += 3
        handed = inbound.MAX_VOICE_HOLDS - 1  # the last pass downloads nothing
        assert (len(delivery.env.voices), rig.bot.calls.count("download")) == (handed, handed)
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED if unknown else texts.NOT_DELIVERED)]
        assert (await updates(rig))[1][0] == (store.UNCERTAIN if unknown else store.ANSWERED)
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_an_owed_text_of_a_former_bot_goes_with_the_owners_next_update(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner records another bot during the pause: the former bot's updates are not polled any more, so its waits
    - also one that owes a text - are dropped at the owner's next update of the new bot."""

    async def body(rig: Rig) -> None:
        other = rig.telegram.add(OTHER_TOKEN, OTHER_BOT_ID)
        await owe_a_text(rig, monkeypatch)
        assert list(inbound._voice_waits(rig.context)) == [(ALICE, BOT_ID, 1)]
        await rig.record(bot_body(OTHER_TOKEN, OTHER_BOT_ID), version=2)
        other.updates = [video(1)]
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert other.sent == [(CHAT, texts.TEXT_ONLY)]
        assert inbound._voice_waits(rig.context) == {}

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "scripted",
    [{"getFile": [refusal(404, "Not Found")]}, {"download": [refusal(503, "busy")] * 70}],
    ids=["not_fetched", "max_holds"],
)
def test_a_text_after_a_download_kept_for_the_pause_is_owed_without_a_new_download(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, scripted: dict[str, list[Any]]
) -> None:
    """A fixed text after a download - `NOT_FETCHED` at once for a `404`, and after `MAX_HOLDS` passes whose downloads
    failed with a server error - that Telegram refuses for the bot's pause is owed as well: the pass after the pause
    asks Telegram for nothing but the text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.files["v1"] = AUDIO
        rig.bot.scripted.update(scripted)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [voice(1)]
        for _ in range(inbound.MAX_HOLDS + 5):
            wait = await poll(rig)
            if "kind=rate_limited" in rig.env.log():
                break
            rig.env.clock.now += max(wait, 1.0)
        asked = rig.bot.calls.count("getFile"), rig.bot.calls.count("download")
        (owed,) = inbound._voice_waits(rig.context).values()
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert (rig.bot.calls.count("getFile"), rig.bot.calls.count("download")) == asked
        assert rig.bot.sent == [(CHAT, owed.owed)] == [(CHAT, texts.NOT_FETCHED)]

    run(store_dsn, monkeypatch, body)


def test_the_voice_wait_is_the_waiting_updates_own_and_dropped_long_after_its_budget() -> None:
    """The poller asks for the wait of the one update that stopped its batch, by owner, bot and update ID: a wait of
    another bot, of another update (for example one settled on another path) or of another owner never counts (driven
    through `_hand_over` with two bots in `test_another_bots_update_with_the_same_id_has_no_wait_of_the_first`)."""
    now = [1000.0]
    context = SimpleNamespace(host=SimpleNamespace(clock=lambda: now[0]))
    assert inbound.voice_wait(context, "owner-1", 1, 1) == 0.0
    waits = inbound._voice_waits(context)
    waits[("owner-1", 1, 1)] = inbound._VoiceWait(until=1500.0, next_at=1020.0)
    waits[("owner-1", 2, 1)] = inbound._VoiceWait(until=1500.0, next_at=1050.0)  # another bot, the same update ID
    waits[("owner-1", 1, 7)] = inbound._VoiceWait(until=1500.0, next_at=1060.0)  # another update, settled meanwhile
    waits[("owner-2", 1, 1)] = inbound._VoiceWait(until=1500.0, next_at=1029.0)
    assert inbound.voice_wait(context, "owner-1", 1, 1) == 20.0  # only the waiting update's own
    assert inbound.voice_wait(context, "owner-1", 2, 1) == 50.0
    assert inbound.voice_wait(context, "owner-1", 1, 2) == 0.0  # an update without a wait
    assert inbound.voice_wait(context, "owner-1", None, 1) == 0.0
    now[0] = 1025.0
    assert inbound.voice_wait(context, "owner-1", 1, 1) == 0.0  # its turn has come: never a negative wait
    owed = inbound._VoiceWait(until=1000.0, next_at=1000.0, budget=False, owed="the text")
    waits[("owner-3", 1, 1)] = owed
    now[0] = 1500.0 + inbound.VOICE_HOLD_MAX_S  # a wait left behind stays until `VOICE_HOLD_MAX_S` past `until`
    assert inbound.voice_wait(context, "owner-2", 1, 1) == 0.0
    assert waits == {("owner-3", 1, 1): owed}  # one that owes a text waits for its update, however long
    now[0] += 10**6
    assert inbound.voice_wait(context, "owner-3", 1, 1) == 0.0
    assert waits == {("owner-3", 1, 1): owed}


def test_a_guest_without_the_voice_route_keeps_the_voice_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A golden with the change `ADR-706` but not `ADR-835` takes no voice message: it is kept (nothing downloaded) as
    a text for an older guest is, until the golden is current or `MAX_HOLDS` ends it."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch, voice=False)
        rig.bot.files["v1"] = AUDIO
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.HOLD_S
        assert "getFile" not in rig.bot.calls
        assert delivery.env.voices == []
        assert (await updates(rig))[1][:2] == (store.HELD, 2)

    run(store_dsn, monkeypatch, body)


def test_an_ended_orchestrator_gets_not_running_for_a_voice_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [voice(1)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.NOT_RUNNING)]
        assert "getFile" not in rig.bot.calls

    run(store_dsn, monkeypatch, body)


def test_classify_tells_voice_messages_and_files_apart() -> None:
    linked = Bot(version=1, bot_id=1, accounts=(Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),))
    found = inbound.classify(voice(1, size=99), linked)
    assert (found.action, found.voice) == (inbound.VOICE, Voice(file_id="v1", duration=12, size=99))
    # a forwarded voice message is no voice message of the user: a prompt that names it as not passed on (ADR-911)
    forwarded = inbound.classify(voice(1, forward_origin={"type": "hidden_user", "date": 1}), linked)
    assert (forwarded.action, forwarded.voice, forwarded.forwarded) == (inbound.PROMPT, None, True)
    assert "[Not passed on: a voice message." in forwarded.text
    edited = voice(1)
    edited["edited_message"] = edited.pop("message")
    assert inbound.classify(edited, linked).action == inbound.TEXT_ONLY
    both = message(1, None, extra={"voice": voice(1)["message"]["voice"], "document": {"file_id": "d"}})
    assert inbound.classify(both, linked).action == inbound.VOICE
    assert inbound.classify(message(1, None, extra={"photo": []}), linked).action == inbound.FILES
    # an animation (a GIF) comes with a `document` as well, as Telegram sends it: the text-only answer, no file
    gif = {"file_id": "g1", "file_unique_id": "g", "mime_type": "video/mp4"}
    animation = message(1, None, extra={"animation": gif, "document": gif})
    assert inbound.classify(animation, linked).action == inbound.TEXT_ONLY
    stranger = voice(1)
    stranger["message"]["from"]["id"] = 9999
    assert inbound.classify(stranger, linked).action == inbound.REFUSE


@pytest.mark.parametrize(
    "found",
    [
        None,
        "voice",
        {"duration": 3},
        {"file_id": "", "duration": 3},
        {"file_id": 7, "duration": 3},
        {"file_id": "x" * (client.FILE_ID_MAX_CHARS + 1), "duration": 3},
        {"file_id": "v1"},
        {"file_id": "v1", "duration": -1},
        {"file_id": "v1", "duration": True},
    ],
)
def test_a_voice_of_another_form_is_no_voice_message(found: object) -> None:
    assert media.voice_of({} if found is None else {"voice": found}) is None


@pytest.mark.parametrize(("size", "expected"), [(None, None), (-5, None), (0, 0), (7, 7), ("7", None)])
def test_a_voice_messages_size_is_kept_only_when_telegram_names_one(size: object, expected: int | None) -> None:
    found: dict[str, object] = {"file_id": "v1", "duration": 0}
    if size is not None:
        found["file_size"] = size
    assert media.voice_of({"voice": found}) == Voice(file_id="v1", duration=0, size=expected)


def test_the_bounds_of_runner_and_guest_are_equal() -> None:
    """The guest checks the decoded audio against the runner's bounds; its transcription bound is the runner's wait."""
    # the guest's modules, only for the comparison
    from agent_guest import orchestrator as guest_orchestrator  # noqa: PLC0415
    from agent_guest import transcribe  # noqa: PLC0415
    from agent_platform import tasks  # noqa: PLC0415

    assert transcribe.MAX_SECONDS == media.VOICE_MAX_SECONDS == 600
    assert transcribe.MAX_AUDIO_BYTES == client.FILE_MAX_BYTES
    assert transcribe.TIMEOUT_SECONDS == guestlink.TRANSCRIBE_TIMEOUT_S
    assert transcribe.PROMPT_MAX == tasks.PROMPT_MAX
    assert transcribe.GRACE_SECONDS == guestlink.TRANSCRIBE_GRACE_S
    assert transcribe.UNAVAILABLE == inbound.TRANSCRIBER_UNAVAILABLE  # the cause the runner holds the update for
    assert set(inbound.REFUSED_VOICE) == {transcribe.UNTRANSCRIBABLE, transcribe.VOICE_TOO_LONG}
    # the causes of the guest's `409 state_conflict` the runner holds a voice message for (`_voice_busy`)
    assert inbound.VOICE_IN_PROGRESS == guest_orchestrator.VOICE_IN_PROGRESS
    assert inbound.TRANSCRIBER_BUSY == guest_orchestrator.TRANSCRIBER_BUSY
    # the runner waits for the guest's worst case - the transcription with its grace, then the tool's run - and the
    # margin of the guest's answer: it never gives up on a guest that is still within its own bounds. The guest's stops
    # - of the leftover units before the unit, of the unit's own name after a wait that ran out - count to the
    # transcription's bound (`test_the_whole_call_stays_within_the_bound_the_runner_counts_on`), so they add nothing
    stops = transcribe.LEFTOVER_STOP_SECONDS + transcribe.STOP_SECONDS
    transcription = transcribe.TIMEOUT_SECONDS + transcribe.GRACE_SECONDS  # the stops and the unit's call, together
    assert stops + transcribe.TIMEOUT_SECONDS + transcribe.STOP_SECONDS <= transcription  # and the unit's own end fits
    worst = transcription + guest_orchestrator.TOOL_TIMEOUT_SECONDS
    assert worst + guestlink.TELEGRAM_MARGIN_S == guestlink.VOICE_TIMEOUT_S
    assert guestlink.TELEGRAM_MARGIN_S > 0
