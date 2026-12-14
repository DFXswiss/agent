-- 20261211193735_telegram_question: The questions the Telegram bridge sent as a poll or as answer buttons (ADR-993).
-- requires: 0077_telegram
--
-- That this store lives on the runner device is part of the open deviation of ADR-706, section "Deviation from E-62 /
-- ADR-538 (open owner decision)".
--
-- `telegram_question`: one row per Telegram message that holds a question of the hosted orchestrator (a poll or a text
-- with answer buttons), per chat it went to: `session_id` and `draft_id` name the assistant message it came from (one
-- question for every chat), `bot_id` the bot that sent it, `poll_id` Telegram's poll ID (NULL for buttons),
-- `sent_date` the message's date (the time of the answer's prompt ID), `texts_ct` the question and its options sealed
-- with the storage key (purpose `telegram_question`, never in clear), `answer_update` the update that answered the
-- question in any of its chats (the first one only), `closed` once the poll was stopped or the buttons taken off,
-- `close_attempts` the failed attempts to close it.
CREATE TABLE runner.telegram_question (
    owner_id uuid NOT NULL,
    chat_id bigint NOT NULL,
    message_id bigint NOT NULL,
    session_id uuid NOT NULL,
    draft_id text NOT NULL,
    bot_id bigint NOT NULL,
    kind text NOT NULL CHECK (kind IN ('poll', 'buttons')),
    poll_id text,
    sent_date bigint NOT NULL CHECK (sent_date >= 0),
    texts_ct bytea NOT NULL,
    answer_update bigint,
    closed boolean NOT NULL DEFAULT false,
    close_attempts integer NOT NULL DEFAULT 0 CHECK (close_attempts >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, bot_id, chat_id, message_id),
    CHECK ((kind = 'poll') = (poll_id IS NOT NULL))
);
CREATE UNIQUE INDEX telegram_question_poll ON runner.telegram_question (owner_id, bot_id, poll_id)
    WHERE poll_id IS NOT NULL;
CREATE INDEX telegram_question_draft ON runner.telegram_question (owner_id, session_id, draft_id);
