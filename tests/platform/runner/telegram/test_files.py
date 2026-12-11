"""ADR-908 (the owner's decision of D-835-2, option F1), inbound: a picture or a file of a linked account is downloaded
and handed to the guest's file route with its name, media type, caption and album; the guest's tool attaches it to a
prompt of the orchestrator's task. The owner's flow: one photo or several files (an album) with a text such as "mach
dafür einen task" - each item reaches the orchestrator as a prompt that names the album, so it creates one task with
every file attached (`--attach`, `tests/platform/tool/test_telegram_files.py`).

As `test_voice`: the poller runs for real (`bridge.poll_once`) against the Bot API double (with `getFile` and the
download) through the runner's own Telegram client, the store is a real PostgreSQL, the guest is the delivery's double.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.telegram import bot, bridge, client, inbound, media, receipts, store, texts
from agent_runner.telegram.bot import Account, Bot

from ..credentials.kit import ALICE
from .support import CHAT, EVENT, MAIN, USER, Rig, guest, message, ok, refusal, run
from .test_inbound import poll, ready, row, updates

PNG = b"\x89PNG\r\n\x1a\nfake-png"
PDF = b"%PDF-1.7 fake"
OVER = client.FILE_MAX_BYTES + 1
LINKED = Bot(version=1, bot_id=1, accounts=(Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),))


def photo(update_id: int, *sizes: tuple[str, int | None], caption: str | None = None, album: Any = None) -> Any:
    """An update with a photo of the linked account in the sizes `(file_id, file_size)`, smallest first, as Telegram
    sends it; with a caption and in an album (`media_group_id`) when named."""
    listed = []
    for file_id, size in sizes:
        found: dict[str, Any] = {"file_id": file_id, "file_unique_id": f"u-{file_id}", "width": 90, "height": 90}
        if size is not None:
            found["file_size"] = size
        listed.append(found)
    extra: dict[str, Any] = {"photo": listed}
    if caption is not None:
        extra["caption"] = caption
    if album is not None:
        extra["media_group_id"] = album
    return message(update_id, None, extra=extra)


def document(update_id: int, file_id: str = "d1", **fields: Any) -> Any:
    """An update with a document of the linked account (`file_name`, `mime_type`, `file_size` and a `caption` as
    named)."""
    caption = fields.pop("caption", None)
    extra: dict[str, Any] = {"document": {"file_id": file_id, "file_unique_id": f"u-{file_id}", **fields}}
    if caption is not None:
        extra["caption"] = caption
    return message(update_id, None, extra=extra)


def test_a_photo_with_its_text_is_handed_over_with_the_file(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner sends a photo with "mach dafür einen task": its largest size within Telegram's download bound is
    downloaded and handed to the guest's file route with its name, type, caption and the update's event ID; nothing is
    answered in the chat (the orchestrator answers by the mirror), and neither the caption nor the file reaches the
    log."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["p-large"] = PNG
        # Telegram's sizes, smallest first; the last one is over the bound by the size it names
        sizes = (("p-small", 10), ("p-large", len(PNG)), ("p-huge", OVER))
        rig.bot.updates = [photo(1, *sizes, caption="mach dafür einen task")]
        assert await poll(rig) == 0.0
        described = {"name": "photo.jpg", "type": "image/jpeg", "caption": "mach dafür einen task", "album": None}
        assert delivery.env.files == [(MAIN, PNG, described)]
        assert (delivery.env.handed, delivery.env.voices, rig.bot.sent) == ([], [], [])
        assert (await updates(rig))[1] == (store.ACCEPTED, 1, EVENT)
        assert [call for call in rig.bot.calls if call in ("getFile", "download")] == ["getFile", "download"]
        assert rig.bot.reactions == [(CHAT, 1, receipts.EMOJI)]  # taken, as a text or a voice message (ADR-706)
        assert "mach dafür" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_documents_keep_their_name_and_type_and_take_fixed_ones_otherwise(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A document keeps the name and media type Telegram names (without parameters); a name the attachment contract
    does not allow or a type of another form is replaced by a fixed one, never refused; an audio file is a file."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        for file_id in ("d1", "d2", "a1"):
            rig.bot.files[file_id] = PDF
        audio = {"audio": {"file_id": "a1", "file_unique_id": "u-a1", "duration": 3, "file_name": "a/b.mp3"}}
        rig.bot.updates = [
            document(1, "d1", file_name="report.pdf", mime_type="Application/PDF; charset=binary", caption="see"),
            document(2, "d2", file_name="..", mime_type="not a type"),
            message(3, None, extra=audio),
        ]
        assert await poll(rig) == 0.0
        assert [described for _s, _d, described in delivery.env.files] == [
            {"name": "report.pdf", "type": "application/pdf", "caption": "see", "album": None},
            {"name": "file", "type": media.DEFAULT_TYPE, "caption": "", "album": None},
            {"name": "audio", "type": media.DEFAULT_TYPE, "caption": "", "album": None},
        ]
        assert len(set(delivery.env.prompt_ids)) == 3  # one prompt per message

    run(store_dsn, monkeypatch, body)


def test_an_album_reaches_the_orchestrator_as_one_prompt_per_file_that_names_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several files sent together (an album: one update per item with the same `media_group_id`, the text on one of
    them) are each handed over as a prompt of their own that names the album, so the orchestrator keeps them together
    and creates one task with all of them; an album ID of another form is not named."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        for file_id in ("p1", "p2", "p3", "p4"):
            rig.bot.files[file_id] = PNG
        rig.bot.updates = [
            photo(1, ("p1", None), caption="mach dafür einen task", album="13579"),
            photo(2, ("p2", None), album="13579"),
            photo(3, ("p3", None), album="13579"),
            photo(4, ("p4", None), album="no spaces allowed"),
        ]
        assert await poll(rig) == 0.0
        assert [(d["caption"], d["album"]) for _s, _d, d in delivery.env.files] == [
            ("mach dafür einen task", "13579"),
            ("", "13579"),
            ("", "13579"),
            ("", None),
        ]
        assert len(set(delivery.env.prompt_ids)) == 4
        assert rig.bot.sent == []
        assert {state for state, _a, _e in (await updates(rig)).values()} == {store.ACCEPTED}

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("update", "scripted", "text", "downloads"),
    [
        (document(1, file_size=OVER), {}, texts.ATTACHMENT_TOO_LARGE, 0),  # by the size the message names
        (photo(1, ("p1", OVER), ("p2", OVER + 9)), {}, texts.ATTACHMENT_TOO_LARGE, 0),  # every size over the bound
        (document(1), {"getFile": [ok({"file_path": "doc/d1.pdf", "file_size": OVER})]}, texts.ATTACHMENT_TOO_LARGE, 0),
        (document(1), {"download": [httpx.Response(200, content=b"\0" * OVER)]}, texts.ATTACHMENT_TOO_LARGE, 1),
        (document(1), {"getFile": [refusal(400, "Bad Request: file is too big")]}, texts.ATTACHMENT_TOO_LARGE, 0),
        (document(1), {"getFile": [refusal(404, "Not Found")]}, texts.ATTACHMENT_NOT_FETCHED, 0),
        (document(1), {"getFile": [ok({"file_id": "d1"})]}, texts.ATTACHMENT_NOT_FETCHED, 0),  # no file path
    ],
    ids=["named_size", "photo_sizes", "get_file_size", "download_length", "too_big", "not_found", "no_path"],
)
def test_an_oversize_or_unfetchable_file_gets_its_text_and_nothing_is_handed_over(
    store_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    update: Any,
    scripted: dict[str, Any],
    *,
    text: str,
    downloads: int,
) -> None:
    """A file over Telegram's download bound (20 MB) - by the size the message names (before anything is downloaded),
    by `getFile`'s size, by the download's length or by Telegram's own refusal - gets the "too large" text of a file;
    one Telegram will not give gets the "could not be fetched" text of a file. Nothing is handed over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        rig.bot.scripted.update(scripted)
        rig.bot.updates = [update]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, text)]
        assert rig.bot.calls.count("download") == downloads
        assert delivery.env.files == []
        assert (await updates(rig))[1][0] == store.ANSWERED
        assert "voice_download_failed" not in rig.env.log()  # a file's failed download is named as one
        if text == texts.ATTACHMENT_NOT_FETCHED:
            assert "file_download_failed owner=" in rig.env.log()
        # the settle is logged with its reason: by what the message names, else the download's
        word = "answered" if text == texts.ATTACHMENT_TOO_LARGE else "not_fetched"
        reason = FILE_REASONS[request.node.callspec.id]
        assert f"{word} owner={ALICE} update_id=1 session_id={MAIN} attempts=1 reason={reason}\n" in rig.env.log()

    run(store_dsn, monkeypatch, body)


FILE_REASONS = {
    "named_size": "too_long_or_large",
    "photo_sizes": "too_long_or_large",
    "get_file_size": "download_too_large",
    "download_length": "download_too_large",
    "too_big": "download_too_large",
    "not_found": "download_invalid",
    "no_path": "download_file_unavailable",
}
"""The reason of each settle of `test_an_oversize_or_unfetchable_file_gets_its_text_and_nothing_is_handed_over`."""


def test_a_file_of_an_account_that_is_not_linked_is_refused_without_a_download(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sender check is unchanged: a photo of another person (or of the linked account in another chat) gets no
    answer, is counted `refused` and is neither downloaded nor handed over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["p1"] = PNG
        stranger = photo(1, ("p1", 10), caption="mach dafür einen task")
        stranger["message"]["from"]["id"] = 9999
        stranger["message"]["chat"]["id"] = 9999
        other_chat = photo(2, ("p1", 10))
        other_chat["message"]["chat"]["id"] = 7777
        rig.bot.updates = [stranger, other_chat]
        assert await poll(rig) == 0.0
        assert (rig.bot.sent, delivery.env.files) == ([], [])
        assert "getFile" not in rig.bot.calls
        assert {state for state, _a, _e in (await updates(rig)).values()} == {store.REFUSED}
        assert (await row(rig)).refused == 2

    run(store_dsn, monkeypatch, body)


def test_a_file_the_tool_will_not_attach_gets_the_refused_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guest's `request_invalid` (the tool would not attach the file; nothing was sent) gets the fixed text that the
    file could not be passed on."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid", cause="invalid_argument")]
        rig.bot.updates = [document(1)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.ATTACHMENT_REFUSED)]
        assert rig.bot.reactions == []  # not taken: no receipt
        assert (await updates(rig))[1][0] == store.ANSWERED

    run(store_dsn, monkeypatch, body)


def test_a_file_whose_hand_over_had_an_unknown_outcome_is_held_and_handed_over_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outcome nobody can tell keeps a file as it keeps a voice message: it is neither downloaded nor handed over
    again before `VOICE_HOLD_S`, then again with the same event ID (the hub refuses a second prompt)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        delivery.env.failures = [GuestUnreachable("orchestrator")]
        rig.bot.updates = [document(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        assert (await updates(rig))[1][0] == store.HELD
        assert await poll(rig) == inbound.VOICE_HOLD_S  # its wait holds: no second download
        assert rig.bot.calls.count("download") == 1
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert len(delivery.env.files) == 2
        assert delivery.env.prompt_ids[0] == delivery.env.prompt_ids[1]
        assert (await updates(rig))[1][0] == store.ACCEPTED

    run(store_dsn, monkeypatch, body)


def test_an_older_golden_gets_not_yet_and_one_that_may_have_it_may_not_have_arrived(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest without the change `ADR-908` answers a file with the fixed text of ADR-835 (nothing is downloaded); a
    file handed over before with an unknown outcome to a guest with it, now on an older golden, gets "may not have
    arrived" instead."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        delivery.env.failures = [GuestUnreachable("orchestrator")]
        rig.bot.updates = [document(1)]
        assert await poll(rig) == inbound.VOICE_HOLD_S
        guest(rig, monkeypatch, files=False)  # the session's VM now runs an older golden
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        rig.bot.updates = [document(2)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent[1:] == [(CHAT, texts.FILES_NOT_YET)]
        assert rig.bot.calls.count("download") == 1
        log = rig.env.log()
        assert f"uncertain owner={ALICE} update_id=1 session_id={MAIN} attempts=2 reason=older_guest" in log
        assert f"answered owner={ALICE} update_id=2 session_id={MAIN} attempts=1 reason=older_guest" in log

    run(store_dsn, monkeypatch, body)


def test_a_file_of_a_form_telegram_does_not_send_gets_not_fetched(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A photo without a usable size (or a document without a `file_id`) names nothing to download: the "could not be
    fetched" text of a file, once per album."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [
            message(1, None, extra={"photo": [], "media_group_id": "g1"}),
            message(2, None, extra={"photo": ["not a size"], "media_group_id": "g1"}),
            message(3, None, extra={"document": {"file_unique_id": "no-id"}}),
        ]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.ATTACHMENT_NOT_FETCHED)] * 2
        assert delivery.env.files == []
        assert "getFile" not in rig.bot.calls
        # each settle is logged (the second file of the album without a text of its own), each a reply to its file
        for update_id in (1, 2, 3):
            line = f"not_fetched owner={ALICE} update_id={update_id} session_id={MAIN} attempts=1 reason=no_file\n"
            assert line in rig.env.log()
        assert [reply["message_id"] for reply in rig.bot.replies if reply] == [1, 3]
        # in the bot's pause: kept, its hold logged, no settle line until the text went
        current = await row(rig)
        nothing = message(4, None, extra={"document": {"file_unique_id": "no-id"}})
        async with bot.opened(rig.context, ALICE) as (found, telegram):
            bot.pause_of(rig.context, ALICE, found.bot_id).hold(5)
            assert await inbound.handle(rig.context, current, found, telegram, nothing) == inbound.WAIT
            assert f"held owner={ALICE} update_id=4 session_id={MAIN} attempt=1 reason=bot_paused" in rig.env.log()
            assert "update_id=4 session_id=" + MAIN + " attempts=1 reason=no_file" not in rig.env.log()
            rig.env.clock.now += 5
            assert await inbound.handle(rig.context, current, found, telegram, nothing) == inbound.SETTLED
        assert f"not_fetched owner={ALICE} update_id=4 session_id={MAIN} attempts=2 reason=no_file" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_the_hub_is_asked_again_after_a_file_of_the_batch(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file's download and hand-over may take minutes, as a voice message's: before the update after it the hub is
    asked again whether this device still serves the owner (`bridge._voice`); a file answered at once by the size it
    names takes no time."""
    assert bridge._voice(document(1), LINKED)
    assert not bridge._voice(document(1, file_size=OVER), LINKED)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        asked = len(rig.hub.sessions)
        rig.bot.updates = [document(1), message(2, "and a text")]
        assert await poll(rig) == 0.0
        assert len(rig.hub.sessions) - asked == 3  # before the long poll, before the batch, and again after the file
        assert (len(delivery.env.files), delivery.env.handed) == (1, [(MAIN, "and a text")])

    run(store_dsn, monkeypatch, body)


def test_the_file_of_a_message() -> None:
    """`media.file_of` and its helpers, for every form Telegram sends and some it does not."""
    sizes = [{"file_id": "s", "file_size": 5}, {"file_id": "m"}, {"file_id": "l", "file_size": OVER}]
    found = media.file_of({"photo": sizes})
    assert found == media.File(file_id="m", name="photo.jpg", type="image/jpeg", size=None, kind="photo")
    over = media.file_of({"photo": [{"file_id": "a", "file_size": OVER + 1}, {"file_id": "b", "file_size": OVER}]})
    assert over is not None
    assert (over.file_id, media.file_too_large(over)) == ("a", texts.ATTACHMENT_TOO_LARGE)
    assert media.file_of({"photo": "not a list"}) is None
    assert media.file_of({"photo": [{"file_id": ""}, {"file_id": 7}]}) is None
    assert media.file_of({"document": "not an object"}) is None
    assert media.file_of({"document": {"file_id": "x" * (client.FILE_ID_MAX_CHARS + 1)}}) is None
    assert media.file_of({"text": "no file"}) is None
    assert media.file_of({"animation": {"file_id": "g"}, "document": {"file_id": "g"}}) is None
    named = media.file_of({"document": {"file_id": "d", "file_name": "a.txt", "file_size": -1, "mime_type": 3}})
    assert named == media.File(file_id="d", name="a.txt", type=media.DEFAULT_TYPE, size=None, kind="document")
    assert media.file_too_large(named) is None
    assert media.media_type("image/PNG") == "image/png"
    assert media.media_type("x" * 120 + "/" + "y" * 10) == media.DEFAULT_TYPE  # over `TYPE_MAX`
    assert media.file_name("a\nb", "document") == "file"
    assert media.caption_of({"caption": "c" * (media.CAPTION_MAX + 5)}) == "c" * media.CAPTION_MAX
    assert media.caption_of({"caption": 5}) == ""
    assert (media.album_label("123"), media.album_label("a b"), media.album_label(None)) == ("123", None, None)


def test_classify_names_the_file_and_its_caption() -> None:
    found = inbound.classify(document(1, file_name="r.pdf", caption="mach dafür einen task"), LINKED)
    assert (found.action, found.text, found.voice) == (inbound.FILES, "mach dafür einen task", None)
    assert found.file == media.File(file_id="d1", name="r.pdf", type=media.DEFAULT_TYPE, size=None, kind="document")
    assert found.download == found.file
    assert "mach dafür" not in repr(found)
    assert inbound.classify(message(1, "a text"), LINKED).download is None


def test_a_file_whose_download_keeps_failing_ends_not_fetched_as_a_reply_and_logged(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file whose download fails for now (a server error) is held, each hold logged with the download's kind; after
    `MAX_HOLDS` passes it gets the "could not be fetched" text of a file as a reply to its message, and the settle is
    logged `not_fetched` with that reason."""
    monkeypatch.setattr(inbound, "MAX_HOLDS", 2)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.files["d1"] = PDF
        rig.bot.scripted["download"] = [httpx.Response(502, content=b"bad gateway")] * 2
        rig.bot.updates = [document(7, file_name="plan.pdf", mime_type="application/pdf")]
        assert await poll(rig) > 0
        assert f"held owner={ALICE} update_id=7 session_id={MAIN} attempt=1 reason=download_server" in rig.env.log()
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.ATTACHMENT_NOT_FETCHED)]
        assert rig.bot.replies == [{"message_id": 7, "allow_sending_without_reply": True}]
        assert delivery.env.files == []
        line = f"not_fetched owner={ALICE} update_id=7 session_id={MAIN} attempts=2 reason=download_server"
        assert line in rig.env.log()

    run(store_dsn, monkeypatch, body)
