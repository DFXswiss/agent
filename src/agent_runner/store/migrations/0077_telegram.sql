-- That this store lives on the runner device is part of the open deviation of ADR-706, section "Deviation from E-62 /
-- ADR-538 (open owner decision)".
--
-- The Telegram bridge of the hosted orchestrator (`telegram/`): IDs, offsets, states and counters only - never a
-- token, a prompt or an output text (the hub and this store keep no content of the channel).
--
-- `telegram_poll`: one row per owner whose hosted orchestrator's newest main session runs on this device
-- (`session_id`, kept also after the session ended, so the fixed text can answer); `record_version`, `record_id` and
-- `bot_id` of the `telegram_bot` record the state belongs to (another ID is another record, also at version 1), `confirmed_version` (the record version whose `getMe` named that
-- bot; `ok` is reported only for it), `linked_version` and `linked_record` (the version and ID of the record this
-- device wrote with a linked account: the poller does not poll while the cached record is that record at an older
-- version; cleared once it is not), the confirmed `update_offset` of `getUpdates`, the bridge `state`
-- with the counters `refused` and `blocked` and what the hub was told last (`reported_*`); `served` once the hub took a
-- status of this device with `session_id`, `retired` once it refused one (it means another session; `session_id` is
-- then the next local candidate it is asked for, `session_created_at` stays the newest one seen).
-- `telegram_update`: one row per update of an owner that is not confirmed at Telegram yet (deleted once the offset
-- passed it): `held` (waits for the orchestrator, `attempts`, or for the end of the bot's pause after a `429`: its fixed
-- text could not go yet), `delivering` (handed to the guest, outcome not known yet: handed over again with the same
-- event ID after a crash), `accepted`, `uncertain`, `refused`, `answered`; `event_id` the prompt's event ID, stored with
-- the first hand-over and used by every later one; `unknown` once any hand-over of it had an outcome nobody can tell
-- (its only fixed text is then "may not have arrived"); `owed` the text a `/start` kept for the pause is owed, decided
-- when it was kept (`notice`: it linked its account; `link_failed`: the right code, but the record was not written).
-- `telegram_out`: the mirror, one row per assistant message of a session and linked chat: `parts_sent` of its parts
-- (stored after each part, so each part goes at least once), `attempts` and `next_at` of the retry.
-- `telegram_notice`: the one-time end-to-end notice per linked Telegram account.
CREATE TABLE runner.telegram_poll (
    owner_id uuid PRIMARY KEY,
    session_id uuid NOT NULL,
    session_created_at timestamptz NOT NULL,
    record_version integer,
    record_id uuid,
    bot_id bigint,
    update_offset bigint NOT NULL DEFAULT 0 CHECK (update_offset >= 0),
    state text NOT NULL DEFAULT 'unchecked'
        CHECK (state IN ('unchecked', 'ok', 'token_revoked', 'conflict', 'unreachable', 'mismatch')),
    refused bigint NOT NULL DEFAULT 0 CHECK (refused >= 0),
    blocked bigint NOT NULL DEFAULT 0 CHECK (blocked >= 0),
    reported_state text,
    reported_refused bigint,
    reported_blocked bigint,
    retired boolean NOT NULL DEFAULT false,
    served boolean NOT NULL DEFAULT false,
    confirmed_version integer,
    linked_version integer,
    linked_record uuid,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE runner.telegram_update (
    owner_id uuid NOT NULL,
    update_id bigint NOT NULL CHECK (update_id >= 0),
    state text NOT NULL
        CHECK (state IN ('held', 'delivering', 'accepted', 'uncertain', 'refused', 'answered')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    event_id uuid,
    unknown boolean NOT NULL DEFAULT false,
    owed text CHECK (owed IN ('notice', 'link_failed')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, update_id)
);
CREATE TABLE runner.telegram_out (
    session_id uuid NOT NULL,
    message_id text NOT NULL,
    chat_id bigint NOT NULL,
    state text NOT NULL CHECK (state IN ('pending', 'sent', 'blocked', 'failed')),
    parts_sent integer NOT NULL DEFAULT 0 CHECK (parts_sent >= 0),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, message_id, chat_id)
);
CREATE TABLE runner.telegram_notice (
    owner_id uuid NOT NULL,
    user_id bigint NOT NULL,
    sent_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, user_id)
);
