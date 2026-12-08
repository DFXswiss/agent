-- 0093_telegram_bot: the user's own Telegram bot for the hosted orchestrator (ADR-706; 02-data-model.md section 2.7).
--
-- The bot token is one credential record of the kind `telegram_bot` per user, sealed under the user's credential key
-- `CK` like every record: the hub stores ciphertext and never sees the token, a person's Telegram ID or a text. The
-- change notices of devices learn the new kind, the device requests the kind `telegram.link` (a code that links a
-- Telegram account to the bot, answered by the device of the owner's hosted orchestrator).
--
-- `telegram_bot_use` is the plaintext the hub needs beside the record: the bot's numeric ID, which the owner's client
-- names when it writes the record, and the state of the bot as the serving device reports it (metadata: a state code,
-- when and by which device, two counters). One user has one bot (`owner_id` unique, like the primary record); one bot
-- serves one user only once that user's token is confirmed: `claimed` is set when the serving device reports `ok` (its
-- `getMe` named the record's bot) and cleared when it reports `token_revoked` or `mismatch` or the record names another
-- bot, and `bot_id` is unique among the claimed rows only - a `bot_id` named without the bot's token never blocks its
-- owner. The row goes with its record. Every change is additive: the previous hub code starts on this schema and never
-- reads the table.

ALTER TABLE hub.credential_notice DROP CONSTRAINT credential_notice_kind_check;
ALTER TABLE hub.credential_notice ADD CONSTRAINT credential_notice_kind_check
  CHECK (kind IN ('github', 'anthropic_api_key', 'claude_subscription', 'mailbox', 'dfx_debug', 'personal_rules',
                  'kas', 'cloudflare_pages', 'telegram_bot'));

ALTER TABLE hub.device_request DROP CONSTRAINT device_request_kind_check;
ALTER TABLE hub.device_request ADD CONSTRAINT device_request_kind_check
  CHECK (kind IN ('github.connect', 'claude.login', 'credential.check', 'mailbox.check', 'github.pull_status',
    'vnc.open', 'mac.restore', 'process.profile', 'terminal.attach', 'telegram.link'));

CREATE TABLE hub.telegram_bot_use (
  credential_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  owner_id      uuid        NOT NULL UNIQUE,
  bot_id        bigint      NOT NULL CHECK (bot_id > 0),
  state         text        NOT NULL DEFAULT 'unchecked'
                CHECK (state IN ('unchecked', 'ok', 'token_revoked', 'conflict', 'unreachable', 'mismatch')),
  refused       integer     NOT NULL DEFAULT 0 CHECK (refused >= 0),
  blocked       integer     NOT NULL DEFAULT 0 CHECK (blocked >= 0),
  state_at      timestamptz NULL,
  device_id     uuid        NULL,
  claimed       boolean     NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX telegram_bot_use_bot_id_key ON hub.telegram_bot_use (bot_id) WHERE claimed;

REVOKE ALL ON hub.telegram_bot_use FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.telegram_bot_use TO {writer};
