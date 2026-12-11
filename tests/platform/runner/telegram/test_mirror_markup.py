"""ADR-706 section 11 (2026-12-10): the mirror sends the orchestrator's Markdown as Telegram HTML, sends a part as
written when Telegram cannot parse its HTML, and shows "typing…" in every linked chat while the session works on a
turn.

Real PostgreSQL and real sealed outbox drafts (the session area's records), the Bot API double (which parses Telegram
HTML as Telegram does, `support.telegram_html`) through the runner's own Telegram client.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.telegram import bot, bridge, markup, mirror, store
from agent_runner.telegram.bot import Revoked

from ..credentials.kit import ALICE
from .support import (
    BOT_ID,
    CHAT,
    LINKED_AT,
    MAIN,
    NORMAL,
    SECOND_CHAT,
    SECOND_USER,
    TOKEN,
    USER,
    Rig,
    bot_body,
    refusal,
    run,
    telegram_html,
)

BOTH = [
    {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
    {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": LINKED_AT},
]
UNPARSABLE = refusal(400, "Bad Request: can't parse entities: Can't find end tag corresponding to start tag \"b\"")
ANSWER = """## Stand der Prüfung

Die **Änderung** ist fertig: `a < b && c > d` gilt.

- Tests grün
  - auch die *Mutationen*
"""


async def ready(rig: Rig, accounts: list[dict[str, Any]] | None = None, state: str = "idle") -> None:
    await rig.record(bot_body(accounts=accounts))
    await rig.session(state=state)
    await bridge.targets(rig.context)
    await rig.served()


async def once(rig: Rig) -> float:
    return await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0)


async def out(rig: Rig) -> dict[tuple[str, int], tuple[str, int, int]]:
    rows = await rig.rows("SELECT message_id, chat_id, state, parts_sent, attempts FROM runner.telegram_out")
    return {(str(r[0]), int(r[1])): (str(r[2]), int(r[3]), int(r[4])) for r in rows}


def test_an_answer_goes_as_telegram_html(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output(ANSWER, "m1")
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, markup.html(ANSWER))]
        assert rig.bot.modes == ["HTML"]
        shown = telegram_html(rig.bot.sent[0][1])
        assert shown is not None
        assert "**" not in shown
        assert "## " not in shown
        assert "`" not in shown
        assert "a < b && c > d" in shown
        assert "Stand der Prüfung" in shown
        assert "• Tests grün" in shown
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, 0)}

    run(store_dsn, monkeypatch, body)


def test_a_long_answer_goes_in_parts_telegram_accepts(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long answer with a long code block full of `<`: every part is HTML Telegram parses (the double refuses any
    other), within 4096 units, and the parts are stored one by one."""
    text = (
        "**Bericht**\n\n" + "Ein Satz mit Umlauten: äöü. " * 200 + "\n\n```\n" + "if a < b && c > d:\n" * 400 + "```\n"
    )

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output(text, "m1")
        assert await once(rig) == 2.0
        expected = markup.parts(text)
        assert len(expected) >= 3
        assert rig.bot.sent == [(CHAT, part.html) for part in expected]
        assert rig.bot.modes == ["HTML"] * len(expected)
        assert all(telegram_html(sent) is not None for _chat, sent in rig.bot.sent)
        assert await out(rig) == {("m1", CHAT): (store.SENT, len(expected), 0)}

    run(store_dsn, monkeypatch, body)


def test_an_unparsable_part_goes_as_written(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram refuses the HTML (`400` "can't parse entities"): the same part goes as written, without a parse mode,
    in the same pass; the next part goes as HTML again, and the refusal is logged without the text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("**eins**", "m1")
        await rig.output("**zwei**", "m2", ts="2026-11-25T10:01:00.000Z")
        rig.bot.scripted["sendMessage"] = [UNPARSABLE]
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "**eins**"), (CHAT, "<b>zwei</b>")]
        assert rig.bot.modes == [None, "HTML"]
        assert rig.bot.calls.count("sendMessage") == 3
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, 0), ("m2", CHAT): (store.SENT, 1, 0)}
        log = rig.env.log()
        assert "runner.telegram mirror_unparsable owner=" in log
        assert "eins" not in log
        assert TOKEN not in log

    run(store_dsn, monkeypatch, body)


def test_a_part_without_html_goes_as_written(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A part `markup.parts` could not fit as HTML (`Part.html` None) goes as written, without a parse mode, at once."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("x <y>", "m1")
        monkeypatch.setattr(markup, "parts", lambda text: [markup.Part(None, text)])
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "x <y>")]
        assert rig.bot.modes == [None]
        assert rig.bot.calls.count("sendMessage") == 1
        assert "mirror_unparsable" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_markup_around_no_text_is_an_empty_text_for_telegram(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The double refuses HTML whose visible text is empty as Telegram does (`400` "message text is empty", no parse
    error): the message fails for that chat like any other `400`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("x", "m1")
        monkeypatch.setattr(markup, "parts", lambda text: [markup.Part("<pre><code> </code></pre>", text)])
        assert await once(rig) == 2.0
        assert rig.bot.sent == []
        assert await out(rig) == {("m1", CHAT): (store.FAILED, 0, 0)}

    run(store_dsn, monkeypatch, body)


def test_markdown_telegram_cannot_parse_reaches_the_chat_as_written(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Emphasis that crosses (`**a _b** c_`) renders to tags Telegram cannot parse; the double refuses them as Telegram
    does, and the text arrives as written."""
    text = "**a _b** c_"

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output(text, "m1")
        assert telegram_html(markup.html(text)) is None
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, text)]
        assert rig.bot.modes == [None]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (refusal(400, "Bad Request: message is too long"), (store.FAILED, 0, 0)),
        (refusal(403, "Forbidden: bot was blocked by the user"), (store.BLOCKED, 0, 0)),
        (refusal(500, "Internal Server Error"), (store.PENDING, 0, 1)),
    ],
)
def test_a_refusal_of_the_part_as_written_is_handled_as_any_send(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, second: Any, expected: tuple[str, int, int]
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("**eins**", "m1")
        rig.bot.scripted["sendMessage"] = [UNPARSABLE, second]
        assert await once(rig) == 2.0
        assert rig.bot.sent == []
        assert await out(rig) == {("m1", CHAT): expected}

    run(store_dsn, monkeypatch, body)


def test_a_429_or_401_after_an_unparsable_part(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `429` of the part as written keeps the message pending and pauses the bot; a `401` is `Revoked`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("**eins**", "m1")
        rig.bot.scripted["sendMessage"] = [UNPARSABLE, refusal(429, retry_after=3)]
        assert await once(rig) == 3.0
        assert (await out(rig))[("m1", CHAT)][:2] == (store.PENDING, 0)
        rig.env.clock.now += 3
        await rig.rows("UPDATE runner.telegram_out SET next_at = now() - interval '1 second' RETURNING 1")
        rig.bot.scripted["sendMessage"] = [UNPARSABLE, refusal(401, "Unauthorized")]
        with pytest.raises(Revoked):
            await once(rig)

    run(store_dsn, monkeypatch, body)


def test_typing_while_the_session_works_renewed_before_it_ends_and_stopped_with_the_turn(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start: a pass while the session works shows "typing…" in every linked chat, after the messages it sent. Repeat:
    renewed when the next pass (2 s on) would come after Telegram's five seconds - every 4 s. Stop: nothing once the
    session is idle again; a new turn shows it at once."""

    async def body(rig: Rig) -> None:
        await ready(rig, BOTH, state="working")
        await rig.output("Ich prüfe das.", "m1")
        assert await once(rig) == 2.0
        assert rig.bot.actions == [(CHAT, "typing"), (SECOND_CHAT, "typing")]
        assert rig.bot.calls[-4:] == ["sendMessage", "sendMessage", "sendChatAction", "sendChatAction"]
        rig.env.clock.now += 2
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 2  # 2 s + the next pass's 2 s: still shown
        rig.env.clock.now += 2
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 4  # 4 s + 2 s would pass Telegram's 5 s: renewed
        await rig.state(MAIN, "prompt_delivering")
        rig.env.clock.now += 4
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 6  # a prompt being delivered is a turn too
        await rig.state(MAIN, "idle")
        rig.env.clock.now += 10
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 6
        await rig.state(MAIN, "working")
        assert await once(rig) == 2.0  # a new turn: at once
        assert len(rig.bot.actions) == 8
        await rig.state(MAIN, "idle")
        rig.env.clock.now += 1
        assert await once(rig) == 2.0
        await rig.state(MAIN, "working")
        rig.env.clock.now += 1
        assert await once(rig) == 2.0  # a turn right after the last one: at once, not after the old renewal time
        assert len(rig.bot.actions) == 10
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_message_in_the_middle_of_a_turn_renews_typing_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message ends the indicator at Telegram: the pass that delivered one renews it at once, also within the 4 s; a
    pass that delivered none waits for the renewal time."""

    async def body(rig: Rig) -> None:
        await ready(rig, state="working")
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 1
        rig.env.clock.now += 1
        await rig.output("Zwischenstand.", "m1", ts="2026-11-25T12:00:00.000Z")
        assert await once(rig) == 2.0
        assert rig.bot.calls[-2:] == ["sendMessage", "sendChatAction"]
        assert len(rig.bot.actions) == 2
        rig.env.clock.now += 1
        assert await once(rig) == 2.0
        assert len(rig.bot.actions) == 2

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("state", ["idle", "suspended", "resuming", "stopping", "stopped", "failed", "agent_starting"])
def test_no_typing_outside_a_turn(store_dsn: str, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    async def body(rig: Rig) -> None:
        ended = state in ("stopped", "failed")  # a session reaches a final state only from a running one
        await ready(rig, state="idle" if ended else state)
        if ended:
            await rig.state(MAIN, state)
        await once(rig)
        assert rig.bot.actions == []

    run(store_dsn, monkeypatch, body)


def test_no_typing_for_a_row_not_served_or_a_record_not_confirmed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, state="working")
        async with rig.env.pool.connection() as conn:
            await store.unserve(conn, ALICE)
        assert await once(rig) == 30.0
        assert rig.bot.actions == []
        await rig.served()
        await rig.record(bot_body(), version=2)  # a new version `getMe` has not confirmed
        assert await once(rig) == 30.0
        assert rig.bot.actions == []

    run(store_dsn, monkeypatch, body)


def test_typing_waits_for_the_bots_pause_and_a_429_of_it_pauses_the_bot(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, BOTH, state="working")
        bot.pause_of(rig.context, ALICE, BOT_ID).hold(5)
        assert await once(rig) == 5.0
        assert rig.bot.actions == []
        assert "sendChatAction" not in rig.bot.calls
        rig.env.clock.now += 5
        rig.bot.scripted["sendChatAction"] = [refusal(429, retry_after=7)]
        assert await once(rig) == 2.0
        assert rig.bot.calls.count("sendChatAction") == 1  # the second chat is not tried while the pause holds
        assert bot.pause_of(rig.context, ALICE, BOT_ID).remaining() == 7.0
        assert rig.env.log().count("runner.telegram typing_failed owner=") == 1  # nothing more tried in the pause
        assert "kind=rate_limited" in rig.env.log()
        assert await once(rig) == 7.0
        rig.env.clock.now += 7
        assert await once(rig) == 2.0
        assert rig.bot.actions == [(CHAT, "typing"), (SECOND_CHAT, "typing")]

    run(store_dsn, monkeypatch, body)


def test_a_429_of_a_message_in_the_same_pass_holds_the_typing_back(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass's own message got a `429`: the pause holds, so no "typing…" is tried in that pass (no request, no
    failure logged), and the first pass after the pause shows it at once."""

    async def body(rig: Rig) -> None:
        await ready(rig, state="working")
        await rig.output("eins", "m1")
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        assert await once(rig) == 3.0
        assert "sendChatAction" not in rig.bot.calls
        assert "typing_failed" not in rig.env.log()
        rig.env.clock.now += 3
        await rig.rows("UPDATE runner.telegram_out SET next_at = now() - interval '1 second' RETURNING 1")
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "eins")]
        assert rig.bot.actions == [(CHAT, "typing")]

    run(store_dsn, monkeypatch, body)


def test_a_revoked_token_on_typing_is_revoked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, state="working")
        rig.bot.scripted["sendChatAction"] = [refusal(401, "Unauthorized")]
        with pytest.raises(Revoked) as raised:
            await once(rig)
        cached = await bot.cached(rig.context, ALICE)
        assert raised.value.record == cached

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "failure",
    [refusal(400), refusal(500), "unreachable"],
)
def test_another_failure_of_typing_is_logged_and_the_other_chats_get_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failure: Any
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, BOTH, state="working")
        rig.bot.scripted["sendChatAction"] = [failure, NORMAL]
        assert await once(rig) == 2.0
        assert rig.bot.actions == [(SECOND_CHAT, "typing")]
        assert "runner.telegram typing_failed owner=" in rig.env.log()
        rig.env.clock.now += 4
        assert await once(rig) == 2.0  # the next renewal tries every chat again
        assert rig.bot.actions[1:] == [(CHAT, "typing"), (SECOND_CHAT, "typing")]

    run(store_dsn, monkeypatch, body)


def test_a_chat_that_blocked_the_bot_gets_no_typing_for_the_rest_of_the_turn(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`403`: logged once, that chat is left out of every renewal of this turn, the other chat goes on; the next turn
    tries it again."""

    async def body(rig: Rig) -> None:
        await ready(rig, BOTH, state="working")
        rig.bot.scripted["sendChatAction"] = [refusal(403, "Forbidden: bot was blocked by the user"), NORMAL]
        assert await once(rig) == 2.0
        for _ in range(3):
            rig.env.clock.now += 4
            assert await once(rig) == 2.0
        assert rig.bot.actions == [(SECOND_CHAT, "typing")] * 4
        assert rig.env.log().count("typing_failed") == 1
        await rig.state(MAIN, "idle")
        assert await once(rig) == 2.0
        await rig.state(MAIN, "working")
        assert await once(rig) == 2.0
        assert rig.bot.actions[-2:] == [(CHAT, "typing"), (SECOND_CHAT, "typing")]

    run(store_dsn, monkeypatch, body)
