"""ADR-993: a question of the hosted orchestrator with fixed options goes to the linked Telegram chats as a poll or as
answer buttons, and the chosen option comes back as the user's prompt.

Real PostgreSQL, the Bot API double through the runner's own Telegram client, the guest's doubles for the hand-over.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx
import pytest

from agent_runner.crypto.ids import uuid7_ms
from agent_runner.crypto.storage import question_context, seal_local
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, bridge, inbound, mirror, questionform, questions, store, texts
from agent_runner.telegram.bot import Revoked
from agent_runner.telegram.client import CALLBACK_TEXT_MAX, TelegramClient, TelegramError, TelegramOptions
from agent_runner.telegram.questionform import Question

from ..credentials.kit import ALICE
from .support import (
    CHAT,
    LINKED_AT,
    MAIN,
    POLL_MESSAGES,
    SECOND_CHAT,
    SECOND_USER,
    TOKEN,
    USER,
    Rig,
    bot_body,
    guest,
    message,
    ok,
    page,
    refusal,
    run,
)

ASKED_AT = "2026-11-25T12:00:00.000Z"
QUESTION = Question(
    questionform.POLL, "Which database?", ("PostgreSQL", "SQLite"), "Which database?", ("PostgreSQL", "SQLite")
)
BUTTONS = Question(questionform.BUTTONS, "Merge now?", ("Yes", "No", "Later"), "Merge now?", ("Yes", "No", "Later"))


def backoff() -> Backoff:
    return Backoff(random=lambda: 0.5)


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, backoff(), {})


async def mirror_once(rig: Rig) -> float:
    return await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0)


async def asked(rig: Rig, question: Question = QUESTION, text: str = "", accounts: list[Any] | None = None) -> None:
    """The orchestrator wrote `text` with the question block, and the mirror sent it."""
    await rig.record(bot_body(accounts=accounts))
    await rig.session()
    await bridge.targets(rig.context)
    await rig.served()
    block = questionform.encode(question)
    await rig.output(f"{text}\n\n{block}" if text else block, "m1", ts=ASKED_AT)
    assert await mirror_once(rig) == 2.0


def vote(update_id: int, option: int | None = 0, *, user: int = USER, poll_id: str = f"poll-{POLL_MESSAGES}") -> Any:
    chosen = [] if option is None else [option]
    sender = {"id": user, "is_bot": False, "first_name": "Test"}
    return {"update_id": update_id, "poll_answer": {"poll_id": poll_id, "user": sender, "option_ids": chosen}}


def press(update_id: int, data: str = "a:0", *, user: int = USER, chat: int = CHAT, message_id: int = 1) -> Any:
    sender = {"id": user, "is_bot": False, "first_name": "Test"}
    held = {"message_id": message_id, "date": 1795000100, "chat": {"id": chat, "type": "private"}, "text": "x"}
    body = {"id": f"cb-{update_id}", "from": sender, "message": held, "chat_instance": "1", "data": data}
    return {"update_id": update_id, "callback_query": body}


async def states(rig: Rig) -> dict[int, str]:
    rows = await rig.rows("SELECT update_id, state FROM runner.telegram_update")
    return {int(r[0]): str(r[1]) for r in rows}


async def question_rows(rig: Rig) -> list[tuple[Any, ...]]:
    return await rig.rows(
        "SELECT chat_id, message_id, kind, poll_id, sent_date, texts_ct, answer_update, closed, close_attempts"
        " FROM runner.telegram_question ORDER BY chat_id, message_id"
    )


# -- the form --------------------------------------------------------------------------------------------------------


def test_the_block_holds_the_question_and_the_text_around_it_is_kept() -> None:
    text = f"Kurze Rückfrage.\n\n{questionform.encode(QUESTION)}\n\nDanke."
    assert questionform.parse(text) == ("Kurze Rückfrage.\n\nDanke.", QUESTION)
    assert questionform.parse(questionform.encode(BUTTONS)) == ("", BUTTONS)
    assert QUESTION.body()["v"] == questionform.VERSION


def _block(body: object) -> str:
    return f"```{questionform.FENCE}\n{json.dumps(body)}\n```"


@pytest.mark.parametrize(
    "change",
    [
        {"v": 2},
        {"kind": "quiz"},
        {"options": "PostgreSQL"},
        {"labels": "PostgreSQL"},
        {"options": ["one"], "labels": ["one"]},
        {"options": [f"o{i}" for i in range(11)], "labels": [f"o{i}" for i in range(11)]},
        {"labels": ["only one"]},
        {"question": " "},
        {"question": "q" * (questionform.QUESTION_MAX + 1)},
        {"title": "t" * (questionform.TITLE_MAX + 1)},
        {"title": "😀" * 151},  # 302 UTF-16 code units: over Telegram's bound
        {"options": ["a", "x" * (questionform.OPTION_MAX + 1)]},
        {"labels": ["a", "x" * (questionform.LABEL_MAX + 1)]},
        {"labels": ["a", 3]},
        {"options": ["Same", "same "], "labels": ["a", "b"]},
        {"labels": ["A", "a"]},
        {"extra": True},
    ],
)
def test_a_block_of_another_form_is_no_question(change: dict[str, Any]) -> None:
    body = {**QUESTION.body(), **change}
    assert questionform.parse(_block(body)) is None


def test_only_one_well_formed_block_is_a_question() -> None:
    block = questionform.encode(QUESTION)
    assert questionform.parse("no block at all") is None
    assert questionform.parse(f"{block}\n\n{block}") is None  # two blocks: the text goes as written
    assert questionform.parse(f"```{questionform.FENCE}\n{{not json}}\n```") is None
    assert questionform.parse(f"```{questionform.FENCE}\n[1, 2]\n```") is None
    assert questionform.parse(f"```{questionform.FENCE}\n{'{' * 100000}}}\n```") is None  # too deep for the parser
    assert questionform.checked([]) is None
    assert questionform.parse(f"text {block}") is None  # the fence opens a line of its own


def test_the_answer_names_the_question_and_the_option_as_written() -> None:
    assert questionform.answer_text("Which\n database?", "SQLite") == (
        "[Answer to the orchestrator's question: Which database?]\n\nSQLite"
    )
    assert questionform.plain(BUTTONS) == "Merge now?\n\n1. Yes\n2. No\n3. Later"
    assert questionform.units("a😀") == 3


# -- out: the mirror -------------------------------------------------------------------------------------------------


def test_the_mirror_sends_the_question_as_a_poll_after_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The text around the block goes first, the poll as the message's last part; the row keeps the question sealed."""

    async def body(rig: Rig) -> None:
        await asked(rig, text="Eine Frage:")
        assert rig.bot.sent == [(CHAT, "Eine Frage:")]
        assert rig.bot.polls == [
            {
                "chat_id": CHAT,
                "question": "Which database?",
                "options": ["PostgreSQL", "SQLite"],
                "message_id": POLL_MESSAGES,
                "poll_id": f"poll-{POLL_MESSAGES}",
            }
        ]
        rows = await question_rows(rig)
        assert [row[:5] for row in rows] == [(CHAT, POLL_MESSAGES, "poll", f"poll-{POLL_MESSAGES}", 1795000200)]
        assert b"PostgreSQL" not in bytes(rows[0][5])  # sealed: no text in clear
        assert await rig.rows("SELECT state, parts_sent FROM runner.telegram_out") == [("sent", 2)]
        assert await mirror_once(rig) == 2.0  # sent once
        assert len(rig.bot.polls) == 1

    run(store_dsn, monkeypatch, body)


def test_the_mirror_sends_buttons_and_a_question_to_every_linked_chat(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        accounts = [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": LINKED_AT},
        ]
        await asked(rig, BUTTONS, accounts=accounts)
        buttons = [{"text": label, "callback_data": f"a:{i}"} for i, label in enumerate(BUTTONS.labels)]
        assert rig.bot.buttons == [(CHAT, 1, buttons), (SECOND_CHAT, 2, buttons)]
        assert rig.bot.sent == [(CHAT, "Merge now?"), (SECOND_CHAT, "Merge now?")]
        assert [row[:4] for row in await question_rows(rig)] == [
            (CHAT, 1, "buttons", None),
            (SECOND_CHAT, 2, "buttons", None),
        ]

    run(store_dsn, monkeypatch, body)


def test_a_poll_telegram_refuses_goes_as_written_with_its_options(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        rig.bot.scripted["sendPoll"] = [refusal(400, "Bad Request: POLL_OPTION_INVALID")]
        await asked(rig)
        assert rig.bot.sent == [(CHAT, questionform.plain(QUESTION))]
        assert await question_rows(rig) == []
        assert "runner.telegram question_refused owner=" in rig.env.log()
        assert "PostgreSQL" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_poll_that_fails_otherwise_is_sent_again_later(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        rig.bot.scripted["sendPoll"] = [refusal(502, "Bad Gateway")]
        await asked(rig, text="Vorweg")
        assert rig.bot.sent == [(CHAT, "Vorweg")]
        assert rig.bot.polls == []
        assert await rig.rows("SELECT state, parts_sent FROM runner.telegram_out") == [("pending", 1)]
        await rig.rows("UPDATE runner.telegram_out SET next_at = NULL RETURNING 1")
        assert await mirror_once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "Vorweg")]  # the text is not sent again
        assert len(rig.bot.polls) == 1

    run(store_dsn, monkeypatch, body)


# -- in: a vote ------------------------------------------------------------------------------------------------------


def test_a_vote_of_the_linked_account_becomes_its_prompt_and_closes_the_poll(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [vote(10, 1)]
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "[Answer to the orchestrator's question: Which database?]\n\nSQLite")]
        assert uuid7_ms(delivery.env.prompt_ids[0]) == 1795000200 * 1000  # the time of the question's message
        assert await states(rig) == {10: store.ACCEPTED}
        assert rig.bot.stopped == [(CHAT, POLL_MESSAGES)]
        assert [row[6:9] for row in await question_rows(rig)] == [(10, True, 0)]
        assert "SQLite" not in rig.env.log()
        assert await mirror_once(rig) == 2.0  # closed once
        assert rig.bot.stopped == [(CHAT, POLL_MESSAGES)]

    run(store_dsn, monkeypatch, body)


def test_a_question_takes_one_answer_only(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second vote - also after the vote was taken back and given again - gets the text that the question is
    closed; a vote taken back is settled without an answer."""

    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.scripted["stopPoll"] = ["unreachable"]  # the poll stays open at Telegram for now
        rig.bot.updates = [vote(10, 0), vote(11, None), vote(12, 1)]
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "[Answer to the orchestrator's question: Which database?]\n\nPostgreSQL")]
        assert await states(rig) == {10: store.ACCEPTED, 11: store.ANSWERED, 12: store.ANSWERED}
        assert rig.bot.sent == [(CHAT, texts.QUESTION_CLOSED)]
        assert rig.bot.stopped == [(CHAT, POLL_MESSAGES)]  # closed at the next try
        assert "question_close_failed owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_vote_of_another_account_never_counts(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch)
        bot_vote = vote(13, 0)
        bot_vote["poll_answer"]["user"]["is_bot"] = True
        chat_vote = {"update_id": 14, "poll_answer": {"poll_id": f"poll-{POLL_MESSAGES}", "voter_chat": {"id": 1}}}
        no_poll = vote(15, 0, poll_id="")
        rig.bot.updates = [vote(12, 0, user=SECOND_USER), bot_vote, chat_vote, no_poll]
        await poll(rig)
        assert delivery.env.handed == []
        assert await states(rig) == {12: store.REFUSED, 13: store.REFUSED, 14: store.REFUSED, 15: store.REFUSED}
        assert rig.bot.sent == []
        assert [row[6] for row in await question_rows(rig)] == [None]  # still open for the linked account
        async with rig.env.pool.connection() as conn:
            found = await store.poll(conn, ALICE)
        assert found is not None
        assert found.refused == 4
        rig.bot.updates = [vote(16, 1)]
        await poll(rig)
        assert len(delivery.env.handed) == 1

    run(store_dsn, monkeypatch, body)


def test_a_vote_for_a_poll_not_known_here_or_of_another_chat_is_closed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        accounts = [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": LINKED_AT},
        ]
        await asked(rig, accounts=accounts)
        delivery = guest(rig, monkeypatch)
        # the second account votes in the poll of the first chat: never its question
        rig.bot.updates = [vote(20, 0, poll_id="poll-unknown"), vote(21, 0, user=SECOND_USER)]
        await poll(rig)
        assert delivery.env.handed == []
        assert rig.bot.sent == [(CHAT, texts.QUESTION_CLOSED), (SECOND_CHAT, texts.QUESTION_CLOSED)]
        assert await states(rig) == {20: store.ANSWERED, 21: store.ANSWERED}

    run(store_dsn, monkeypatch, body)


def test_a_vote_in_any_chat_answers_the_question_in_every_chat(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        accounts = [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": LINKED_AT},
        ]
        await asked(rig, accounts=accounts)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [vote(30, 1, user=SECOND_USER, poll_id=f"poll-{POLL_MESSAGES + 1}"), vote(31, 0)]
        await poll(rig)
        assert [text for _sid, text in delivery.env.handed] == [
            "[Answer to the orchestrator's question: Which database?]\n\nSQLite"
        ]
        assert rig.bot.sent == [(CHAT, texts.QUESTION_CLOSED)]
        assert sorted(rig.bot.stopped) == [(CHAT, POLL_MESSAGES), (SECOND_CHAT, POLL_MESSAGES + 1)]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("question", "answer", "option"), [(QUESTION, vote(2, 1), "SQLite"), (BUTTONS, press(2, "a:2"), "Later")]
)
def test_an_answer_behind_a_kept_message_is_kept_and_handed_over_after_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, question: Question, answer: Any, option: str
) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, question)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        before = list(rig.bot.sent)
        rig.bot.updates = [message(1, "first"), answer]
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [*before, (CHAT, page(texts.NOT_RUNNING)), (CHAT, texts.KEPT)]
        assert delivery.env.handed == []
        await rig.state(MAIN, "idle")
        await poll(rig)
        chosen = f"[Answer to the orchestrator's question: {question.question}]\n\n{option}"
        assert delivery.env.handed == [(MAIN, "first"), (MAIN, chosen)]
        assert await states(rig) == dict.fromkeys((1, 2), store.ACCEPTED)

    run(store_dsn, monkeypatch, body)


def test_an_answer_waits_and_is_handed_over_like_a_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hand-over of an answer is that of a typed text: a guest that is not ready keeps it, and the update counts as
    its question's answer while it waits."""

    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch, vm=False)
        rig.bot.updates = [vote(40, 1)]
        await poll(rig)
        assert await states(rig) == {40: store.HELD}
        assert delivery.env.handed == []
        monkeypatch.setattr(inbound, "vm_running", _running)
        await poll(rig)
        assert len(delivery.env.handed) == 1
        assert await states(rig) == {40: store.ACCEPTED}

    run(store_dsn, monkeypatch, body)


async def _running(_env: Any, _session: Any) -> Any:
    return object()


def test_a_typed_reply_is_a_prompt_while_the_question_is_open(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(50, "Lieber MySQL")]
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "Lieber MySQL")]
        assert [row[6] for row in await question_rows(rig)] == [None]
        assert rig.bot.stopped == []

    run(store_dsn, monkeypatch, body)


def test_a_question_whose_texts_do_not_open_is_closed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        delivery = guest(rig, monkeypatch)
        await rig.rows("UPDATE runner.telegram_question SET texts_ct = '\\x00'::bytea RETURNING 1")
        rig.bot.updates = [vote(60, 0)]
        await poll(rig)
        assert delivery.env.handed == []
        assert rig.bot.sent == [(CHAT, texts.QUESTION_CLOSED)]

    run(store_dsn, monkeypatch, body)


# -- in: a press -----------------------------------------------------------------------------------------------------


def test_a_press_of_the_linked_account_becomes_its_prompt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [press(70, "a:2")]
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "[Answer to the orchestrator's question: Merge now?]\n\nLater")]
        assert uuid7_ms(delivery.env.prompt_ids[0]) == 1795000100 * 1000
        assert rig.bot.callbacks == [("cb-70", "✓ Later")]
        assert rig.bot.unbuttoned == [(CHAT, 1)]
        rig.bot.updates = [press(71, "a:0")]
        await poll(rig)  # a second press: closed
        assert rig.bot.callbacks[-1] == ("cb-71", questions.CLOSED_NOTICE)
        assert rig.bot.sent[-1] == (CHAT, texts.QUESTION_CLOSED)
        assert len(delivery.env.handed) == 1

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "update",
    [
        press(80, user=SECOND_USER, chat=SECOND_CHAT),
        press(80, chat=SECOND_CHAT),
        {"update_id": 80, "callback_query": {"id": "cb", "from": {"id": USER, "is_bot": True}, "data": "a:0"}},
        {"update_id": 80, "callback_query": {"id": "cb", "from": {"id": USER, "is_bot": False}, "data": "a:0"}},
        {
            "update_id": 80,
            "callback_query": {
                "id": "cb",
                "from": {"id": USER, "is_bot": False},
                "message": {"message_id": 1, "chat": {"id": CHAT, "type": "group"}},
                "data": "a:0",
            },
        },
    ],
)
def test_a_press_of_another_account_or_chat_never_counts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, update: Any
) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [update]
        await poll(rig)
        assert delivery.env.handed == []
        assert rig.bot.callbacks == []  # a stranger gets no answer at all
        assert await states(rig) == {80: store.REFUSED}

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("data", ["a:x", "b:0", "a:", "a:7", "a:²", None])
def test_a_press_of_another_form_is_settled_without_an_answer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, data: str | None
) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        delivery = guest(rig, monkeypatch)
        update = press(90)
        update["callback_query"]["data"] = data
        rig.bot.updates = [update]
        await poll(rig)
        assert delivery.env.handed == []
        assert rig.bot.callbacks == [("cb-90", None)]
        assert rig.bot.sent == [(CHAT, "Merge now?")]
        assert await states(rig) == {90: store.ANSWERED}

    run(store_dsn, monkeypatch, body)


def test_a_press_on_a_message_not_known_here_is_closed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        guest(rig, monkeypatch)
        unknown = press(91, message_id=77)
        unknown["callback_query"].pop("id")  # no ID: nothing to answer
        rig.bot.updates = [press(90, message_id=77), unknown]
        await poll(rig)
        assert rig.bot.callbacks == [("cb-90", questions.CLOSED_NOTICE)]
        assert rig.bot.sent[-2:] == [(CHAT, texts.QUESTION_CLOSED), (CHAT, texts.QUESTION_CLOSED)]

    run(store_dsn, monkeypatch, body)


def test_answering_a_press_is_best_effort(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        delivery = guest(rig, monkeypatch)
        rig.bot.scripted["answerCallbackQuery"] = [refusal(400, "Bad Request: query is too old")]
        rig.bot.updates = [press(92, "a:1")]
        await poll(rig)
        assert len(delivery.env.handed) == 1
        assert "runner.telegram callback_failed owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_without_the_storage_key_every_answer_is_closed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        guest(rig, monkeypatch)
        monkeypatch.setattr(inbound, "runtime", lambda _context: None)
        rig.bot.updates = [press(93, "a:1")]
        await poll(rig)
        assert rig.bot.callbacks == [("cb-93", questions.CLOSED_NOTICE)]

    run(store_dsn, monkeypatch, body)


# -- closing ---------------------------------------------------------------------------------------------------------


def test_closing_is_tried_again_and_given_up(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        guest(rig, monkeypatch)
        rig.bot.scripted["stopPoll"] = [refusal(502, "Bad Gateway")] * questions.CLOSE_ATTEMPTS
        rig.bot.updates = [vote(100, 0)]
        await poll(rig)
        for _ in range(questions.CLOSE_ATTEMPTS + 2):
            await mirror_once(rig)
        assert rig.bot.calls.count("stopPoll") == questions.CLOSE_ATTEMPTS
        assert [row[7:9] for row in await question_rows(rig)] == [(False, questions.CLOSE_ATTEMPTS)]

    run(store_dsn, monkeypatch, body)


def test_closing_waits_for_the_pause_and_a_401_is_revoked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig, BUTTONS)
        guest(rig, monkeypatch)
        rig.bot.scripted["editMessageReplyMarkup"] = [refusal(429, "Too Many Requests", retry_after=5)]
        rig.bot.updates = [press(110, "a:0")]
        await poll(rig)
        assert rig.bot.unbuttoned == []
        assert [row[7:9] for row in await question_rows(rig)] == [(False, 0)]  # no attempt counted for the pause
        async with bot.opened(rig.context, ALICE) as (_found, client):
            await questions.close_owed(rig.context, ALICE, client)  # the pause holds: nothing is tried
        assert rig.bot.calls.count("editMessageReplyMarkup") == 1
        bot.pause_of(rig.context, ALICE, rig.bot.bot_id).until = 0.0
        rig.bot.scripted["editMessageReplyMarkup"] = [refusal(401, "Unauthorized")]
        async with bot.opened(rig.context, ALICE) as (_found, client):
            with pytest.raises(Revoked):
                await questions.close_owed(rig.context, ALICE, client)
            await questions.close_owed(rig.context, ALICE, client)
        assert rig.bot.unbuttoned == [(CHAT, 1)]

    run(store_dsn, monkeypatch, body)


def test_a_message_closed_before_counts_as_closed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        guest(rig, monkeypatch)
        rig.bot.scripted["stopPoll"] = [refusal(400, "Bad Request: poll has already been closed")]
        rig.bot.updates = [vote(120, 0)]
        await poll(rig)
        assert [row[7:9] for row in await question_rows(rig)] == [(True, 0)]

    run(store_dsn, monkeypatch, body)


def test_old_questions_are_pruned(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        await rig.rows("UPDATE runner.telegram_question SET created_at = now() - interval '31 days' RETURNING 1")
        async with rig.env.pool.connection() as conn:
            await store.prune_questions(conn)
        assert await question_rows(rig) == []

    run(store_dsn, monkeypatch, body)


# -- the client ------------------------------------------------------------------------------------------------------


def _client(handler: Any) -> TelegramClient:
    return TelegramClient(TOKEN, TelegramOptions(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(
    ("method", "result"),
    [
        ("send_poll", {"message_id": 1, "date": 1}),
        ("send_poll", {"message_id": 1, "date": 1, "poll": {"id": ""}}),
        ("send_poll", {"message_id": 1, "date": -1, "poll": {"id": "p"}}),
        ("send_poll", True),
        ("send_buttons", {"message_id": 1}),
        ("stop_poll", True),
        ("remove_buttons", "text"),
        ("answer_callback", {"ok": 1}),
    ],
)
def test_a_question_answer_of_the_wrong_form_is_invalid(method: str, result: object) -> None:
    async def main() -> None:
        async with _client(lambda _request: ok(result)) as client:
            call: Callable[[], Awaitable[object]] = {
                "send_poll": lambda: client.send_poll(CHAT, "q", ["a", "b"]),
                "send_buttons": lambda: client.send_buttons(CHAT, "q", ["a", "b"]),
                "stop_poll": lambda: client.stop_poll(CHAT, 1),
                "remove_buttons": lambda: client.remove_buttons(CHAT, 1),
                "answer_callback": lambda: client.answer_callback("cb", None),
            }[method]
            with pytest.raises(TelegramError) as raised:
                await call()
            assert raised.value.kind == "invalid"

    asyncio.run(main())


def test_the_client_asks_for_votes_and_presses_and_cuts_a_notice() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return ok([] if request.url.path.endswith("getUpdates") else True)

    async def main() -> None:
        async with _client(handler) as client:
            await client.get_updates(None, 0)
            await client.answer_callback("cb", "x" * 500)
            await client.answer_callback("cb", "")
            await client.remove_buttons(CHAT, 1)
            with pytest.raises(ValueError, match="UTF-16"):
                await client.send_buttons(CHAT, "", ["a"])

    asyncio.run(main())
    assert seen[0]["allowed_updates"] == ["message", "edited_message", "poll_answer", "callback_query"]
    assert len(seen[1]["text"]) == CALLBACK_TEXT_MAX
    assert "text" not in seen[2]


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'{"question": 1, "options": [], "labels": []}',
        b'{"question": "q", "options": "a", "labels": []}',
        b'{"question": "q", "options": ["a"], "labels": "a"}',
        b'{"question": "q", "options": ["a", "b"], "labels": ["a"]}',
        b'{"question": "q", "options": ["a", 2], "labels": ["a", "b"]}',
        b"not json",
    ],
)
def test_sealed_texts_of_another_form_do_not_open(raw: bytes) -> None:
    key = bytes(range(32))
    asked = store.Asked(ALICE, CHAT, 7, MAIN, "m1", 1, "poll", "p", 0, b"", None, False, 0)
    sealed = seal_local(key, questions.PURPOSE, question_context(ALICE, CHAT, 7), raw)
    assert questions._opened(key, replace(asked, texts_ct=sealed)) is None
    good = questions._seal(key, ALICE, CHAT, 7, QUESTION)
    found = questions._opened(key, replace(asked, texts_ct=good))
    assert found == ("Which database?", ["PostgreSQL", "SQLite"], ["PostgreSQL", "SQLite"])


def test_the_storage_key_seals_the_question_to_its_row(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await asked(rig)
        rows = await rig.rows("SELECT chat_id, message_id FROM runner.telegram_question")
        sync = runtime(rig.context)
        assert sync is not None
        # the ciphertext of one row does not open under another row's key
        await rig.rows("UPDATE runner.telegram_question SET message_id = message_id + 1 RETURNING 1")
        guest(rig, monkeypatch)
        rig.bot.updates = [vote(130, 0)]
        await poll(rig)
        assert rig.bot.sent == [(CHAT, texts.QUESTION_CLOSED)]
        assert rows == [(CHAT, POLL_MESSAGES)]

    run(store_dsn, monkeypatch, body)
